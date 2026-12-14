"""Semantic UI Phase 4: Child-App Adoption tests (relations, G1 redaction, nav/actions, guided workflows, dashboards)."""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
import subprocess
import uuid
from pathlib import Path
from shutil import which

import psycopg
import pytest
from goliath_app.semantic.guided_workflow import (
    GuidedWorkflowActionBinding,
    GuidedWorkflowAttribute,
    GuidedWorkflowCatalog,
    GuidedWorkflowEntity,
    GuidedWorkflowRelation,
    generate_guided_workflow,
)

from goliath_omics.seed.meta_classes import seed as seed_omics_meta_classes
from goliath_omics.seed.semantic_catalog import seed as seed_omics_semantic
from goliath_omics.semantic.catalog import (
    SEMANTIC_CATALOG,
    SEMANTIC_RELATIONS,
    SEMANTIC_REQUESTS,
)
from goliath_omics.semantic.export import export_catalog_document
from goliath_omics.semantic.models import StudyStartRequestParams

REPO_ROOT = Path(__file__).resolve().parents[1]
EXO_DIR = REPO_ROOT / "exo"
DOMAIN_APPLY = REPO_ROOT / "scripts" / "apply_domain_schema.sh"
TEST_DB = "goliath_omics_phase4_test"


def _app_sql_dir() -> Path | None:
    override = os.environ.get("GOLIATH_APP_SQL_DIR")
    if override and Path(override).is_dir():
        return Path(override)
    for candidate in (
        REPO_ROOT / "_goliathapp" / "workflow_engine" / "sql_pg",
        REPO_ROOT / "_goliathapp_portal" / "workflow_engine" / "sql_pg",
        Path("/tmp/goliathapp/workflow_engine/sql_pg"),
    ):
        if candidate.is_dir():
            return candidate
    return None


def _pg_env(dbname: str = "postgres") -> dict[str, str]:
    env = os.environ.copy()
    env["PGHOST"] = os.environ.get("POSTGRES_HOST", env.get("PGHOST", "localhost"))
    env["PGPORT"] = os.environ.get("POSTGRES_PORT", env.get("PGPORT", "5432"))
    env["PGUSER"] = os.environ.get("POSTGRES_USER", env.get("PGUSER", "postgres"))
    env["PGPASSWORD"] = os.environ.get("POSTGRES_PASSWORD", env.get("PGPASSWORD", "methyl"))
    env["PGDATABASE"] = dbname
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


# ---------------------------------------------------------------------------
# Unit tests (no PostgreSQL required)
# ---------------------------------------------------------------------------


def test_phase4_entities_and_requests_registered() -> None:
    entity_codes = {e.code for e in SEMANTIC_CATALOG}
    for required in (
        "customer",
        "patient",
        "sample",
        "lab_batch",
        "study",
        "sequencing_run",
        "alignment_result",
    ):
        assert required in entity_codes

    request_codes = {r.request_code for r in SEMANTIC_REQUESTS}
    for required_req in (
        "omics.lab_batch.list",
        "omics.study.list",
        "omics.study.request_start",
        "omics.sequencing_run.list",
        "omics.alignment_result.list",
    ):
        assert required_req in request_codes


def test_hipaa_attribute_sensitivity_annotations() -> None:
    by_code = {e.code: {a.code: a.sensitivity for a in e.attributes} for e in SEMANTIC_CATALOG}
    # O10 / O11 G1 restricted fields
    assert by_code["patient"]["external_id"] == "restricted"
    assert by_code["patient"]["year_born"] == "restricted"
    # O24 sensitive clinical fields
    for field in ("name", "sex", "race", "ethnicity"):
        assert by_code["patient"][field] == "sensitive"
    for field in ("sample_name", "age", "bmi", "stage"):
        assert by_code["sample"][field] == "sensitive"
    assert by_code["sequencing_run"]["sample_name"] == "sensitive"
    assert by_code["alignment_result"]["sample_name"] == "sensitive"
    for field in ("bam_path", "output_dir", "qc_metrics_path"):
        assert by_code["alignment_result"][field] == "internal"


def test_relation_graph_covers_omics_chain() -> None:
    rel_index = {(r.source_entity, r.code): r for r in SEMANTIC_RELATIONS}
    required_edges = (
        ("omics.customer", "studies", "omics.study", "one_to_many", True),
        ("omics.study", "samples", "omics.sample", "many_to_many", False),
        ("omics.patient", "samples", "omics.sample", "one_to_many", True),
        ("omics.sample", "lab_batches", "omics.lab_batch", "many_to_many", False),
        ("omics.lab_batch", "sequencing_runs", "omics.sequencing_run", "one_to_many", True),
        ("omics.study", "sequencing_runs", "omics.sequencing_run", "one_to_many", True),
        (
            "omics.sequencing_run",
            "alignment_results",
            "omics.alignment_result",
            "one_to_many",
            True,
        ),
    )
    for src, code, tgt, card, is_hier in required_edges:
        rel = rel_index[(src, code)]
        assert rel.target_entity == tgt
        assert rel.cardinality == card
        assert rel.is_hierarchical is is_hier

    # Meta-first relation join attributes: never join on legacy cfg_study_row_id or source_node_execution_id
    assert rel_index[("omics.study", "sequencing_runs")].source_attribute_code == "study_id"
    assert rel_index[("omics.study", "sequencing_runs")].target_attribute_code == "study_id"
    assert rel_index[("omics.sequencing_run", "study")].source_attribute_code == "study_id"
    assert rel_index[("omics.sequencing_run", "study")].target_attribute_code == "study_id"
    assert rel_index[("omics.sequencing_run", "alignment_results")].source_attribute_code == "sequencing_run_id"
    assert rel_index[("omics.sequencing_run", "alignment_results")].target_attribute_code == "sequencing_run_id"
    assert rel_index[("omics.alignment_result", "sequencing_run")].source_attribute_code == "sequencing_run_id"
    assert rel_index[("omics.alignment_result", "sequencing_run")].target_attribute_code == "sequencing_run_id"
    assert rel_index[("omics.sample", "sequencing_runs")].source_attribute_code == "meta_object_id"
    assert rel_index[("omics.sample", "sequencing_runs")].target_attribute_code == "sample_id"
    assert rel_index[("omics.lab_batch", "sequencing_runs")].source_attribute_code == "meta_object_id"
    assert rel_index[("omics.lab_batch", "sequencing_runs")].target_attribute_code == "lab_batch_id"
    assert rel_index[("omics.customer", "studies")].source_attribute_code == "meta_object_id"
    assert rel_index[("omics.customer", "studies")].target_attribute_code == "customer_id"


def test_study_start_request_has_zero_raw_json_params() -> None:
    schema = StudyStartRequestParams.model_json_schema(mode="serialization")
    props = schema.get("properties", {})
    assert "study_row_id" in props
    assert "stage" in props
    assert "workflow_version_id" in props
    for prop_name in props:
        assert "json" not in prop_name.lower(), f"raw JSON param not allowed: {prop_name}"


def test_exograph_schema_enforces_g1_restricted_access() -> None:
    exo_file = EXO_DIR / "src" / "index.exo"
    ts_file = EXO_DIR / "src" / "semantic.ts"
    assert exo_file.is_file()
    assert ts_file.is_file()
    exo_text = exo_file.read_text(encoding="utf-8")
    assert "type OmicsStudyEntity" in exo_text
    assert "type OmicsLabBatchEntity" in exo_text
    assert "type OmicsSequencingRunEntity" in exo_text
    assert "type OmicsAlignmentResultEntity" in exo_text
    assert "@access(false) externalId: String?" in exo_text
    assert "@access(false) yearBorn: Int?" in exo_text
    ts_text = ts_file.read_text(encoding="utf-8")
    assert '"external_id"' in ts_text
    assert '"year_born"' in ts_text


def test_python_guided_workflow_from_study_branches_and_redacts_restricted() -> None:
    doc = export_catalog_document()
    entities: list[GuidedWorkflowEntity] = []
    for edoc in doc["entities"].values():
        attrs = tuple(
            GuidedWorkflowAttribute(
                code=a["code"],
                column_name=a["column_name"],
                json_type=a["json_type"],
                role=a["role"],
                sensitivity=a["sensitivity"],
                required=a["role"] == "key",
            )
            for a in edoc["attributes"]
        )
        entities.append(
            GuidedWorkflowEntity(
                namespace=edoc["namespace"],
                code=edoc["code"],
                display_name=edoc["display_name"],
                description=edoc["description"],
                meta_class_name=edoc["meta_class_name"],
                attributes=attrs,
            )
        )

    relations = tuple(
        GuidedWorkflowRelation(
            namespace=r["namespace"],
            source_entity=r["source_entity"],
            target_entity=r["target_entity"],
            code=r["code"],
            display_name=r["display_name"],
            description=r["description"],
            inverse_code=r["inverse_code"],
            cardinality=r["cardinality"],
            min_card=r["min_card"],
            max_card=r["max_card"],
            is_hierarchical=r["is_hierarchical"],
            source_attribute_code=r["source_attribute_code"],
            target_attribute_code=r["target_attribute_code"],
            navigation_role=r["navigation_role"],
            allowed_transitions=tuple(r["allowed_transitions"]),
        )
        for r in doc["relations"].values()
    )

    study_action = GuidedWorkflowActionBinding(
        action_name="study.request_start",
        entity_fqn="omics.study",
        method_name="request_study_start",
        class_name="omics/Study",
        display_name="Request study start",
        description="Queue a typed study workflow start.",
        params_schema=StudyStartRequestParams.model_json_schema(mode="serialization"),
    )

    snapshot = GuidedWorkflowCatalog(
        entities=tuple(entities),
        relations=relations,
        action_bindings=(study_action,),
    )
    generated = generate_guided_workflow(
        snapshot,
        namespace="omics",
        entity_code="study",
        max_depth=3,
    )
    node_types = {n.node_type for n in generated.spec.nodes}
    assert "IF" in node_types
    assert "SWITCH" in node_types or "FOREACH" in node_types

    # Verify zero restricted fields leak into any guided step form
    for step in generated.plan.steps:
        field_codes = {a.get("code") for a in step.attributes}
        param_keys = set((step.params_schema.get("properties") or {}).keys())
        all_keys = field_codes | param_keys
        assert "external_id" not in all_keys
        assert "year_born" not in all_keys
        assert "request_json" not in all_keys


# ---------------------------------------------------------------------------
# PostgreSQL integration tests (Phase 1-3 + Phase 4 end-to-end)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def phase4_pg_env() -> dict[str, str]:
    if not which("psql"):
        pytest.skip("psql not installed")
    app_sql = _app_sql_dir()
    if app_sql is None:
        pytest.skip("GoliathApp sql_pg not found")
    assert app_sql is not None
    apply_sh = app_sql / "apply_schema.sh"
    nav_seed = app_sql / "seed_platform_nav_tree.sql"
    if not apply_sh.is_file() or not nav_seed.is_file():
        pytest.skip("GoliathApp apply_schema.sh or seed_platform_nav_tree.sql missing")

    admin = _pg_env("postgres")
    try:
        _psql("SELECT 1", admin)
    except RuntimeError:
        pytest.skip("PostgreSQL not reachable")

    _psql(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)', admin)
    _psql(f'CREATE DATABASE "{TEST_DB}"', admin)
    env = _pg_env(TEST_DB)

    subprocess.run(["bash", str(apply_sh)], env=env, check=True, cwd=str(app_sql))

    email = f"phase4-admin-{uuid.uuid4().hex[:8]}@test"
    user_id = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Users" ("FullName", email, "Active")
            VALUES ('Phase4 Admin', '{email}', 1) RETURNING "ID"
            """,
            env,
        )
    )
    org_row = _psql(f"SELECT * FROM portal.sp_organization_create('Phase4Org-{user_id}')", env)
    org_id = int(org_row.split("|")[0])
    _psql(f"SELECT grant_id FROM portal.sp_organization_set_admin({org_id}, {user_id})", env)
    subprocess.run(["psql", "-q", "-v", "ON_ERROR_STOP=1", "-f", str(nav_seed)], env=env, check=True)
    subprocess.run(["bash", str(DOMAIN_APPLY)], env=env, check=True, cwd=str(REPO_ROOT))

    # Seed Meta clinical class fields, then semantic entities, attributes (with sensitivity), relations, requests, nav & action bindings.
    with psycopg.connect(
        host=env["PGHOST"],
        port=env["PGPORT"],
        dbname=env["PGDATABASE"],
        user=env["PGUSER"],
        password=env["PGPASSWORD"],
    ) as conn:
        seed_omics_meta_classes(conn)
        seed_omics_semantic(conn)

    # Create a session and select the organization_admin active role.
    scope_id = int(
        _psql(
            f"""SELECT "ScopeID" FROM "RBAC"."Scopes" WHERE "ScopeType" = 'organization' LIMIT 1""",
            env,
        )
    )
    role_id = int(
        _psql(
            """SELECT "ID" FROM "RBAC"."Roles" WHERE "Name" = 'organization_admin' LIMIT 1""",
            env,
        )
    )
    token = f"phase4_tok_{uuid.uuid4().hex}"
    session_id = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Sessions" ("UserID", "ActiveScopeID", "Created")
            VALUES ({user_id}, {scope_id}, now())
            RETURNING "ID"
            """,
            env,
        )
    )
    _psql(
        f"""
        INSERT INTO "RBAC"."SessionTokens" ("SessionID", "TokenHash", "ExpiresAtUtc", "LastRefreshedAtUtc")
        VALUES ({session_id}, wf.wf_sha256_text('{token}'), now() + interval '1 hour', now())
        """,
        env,
    )
    _psql(f"SELECT * FROM portal.sp_session_set_active_role('{token}', {role_id})", env)
    env["PHASE4_SESSION_TOKEN"] = token
    return env


def test_pg_relations_and_metalinks_synced(phase4_pg_env: dict[str, str]) -> None:
    rel_count = int(
        _psql(
            "SELECT count(*) FROM portal.semantic_relation WHERE namespace = 'omics'",
            phase4_pg_env,
        )
    )
    assert rel_count >= len(SEMANTIC_RELATIONS)

    linked_count = int(
        _psql(
            "SELECT count(*) FROM portal.semantic_relation WHERE namespace = 'omics' AND meta_link_id IS NOT NULL",
            phase4_pg_env,
        )
    )
    assert linked_count >= len(SEMANTIC_RELATIONS)

    missing_fields = int(
        _psql(
            "SELECT count(*) FROM omics_clinical.fn_semantic_attribute_fields() WHERE status = 'missing'",
            phase4_pg_env,
        )
    )
    assert missing_fields == 0


def test_pg_sensitivity_and_g1_plaintext_write_blocked(phase4_pg_env: dict[str, str]) -> None:
    restricted = _psql(
        """
        SELECT string_agg(a.code, ',' ORDER BY a.code)
        FROM portal.semantic_attribute a
        JOIN portal.semantic_entity e ON e.id = a.entity_id
        WHERE e.namespace = 'omics' AND e.code = 'patient' AND a.sensitivity = 'restricted'
        """,
        phase4_pg_env,
    )
    assert restricted == "external_id,year_born"

    patient_entity_id = int(
        _psql(
            "SELECT id FROM portal.semantic_entity WHERE namespace = 'omics' AND code = 'patient'",
            phase4_pg_env,
        )
    )
    token = phase4_pg_env["PHASE4_SESSION_TOKEN"]
    with pytest.raises(RuntimeError, match="restricted attribute"):
        _psql(
            f"""
            SELECT portal.sp_session_invoke_semantic_method(
              '{token}',
              'study.request_start',
              {patient_entity_id},
              '1',
              '{{"external_id": "plaintext-leak"}}'::jsonb
            )
            """,
            phase4_pg_env,
        )


def test_pg_dynamic_nav_and_action_bindings(phase4_pg_env: dict[str, str]) -> None:
    token = phase4_pg_env["PHASE4_SESSION_TOKEN"]
    nav_count = int(
        _psql(
            f"""
            SELECT count(*)
            FROM portal.sp_session_list_semantic_nav_bindings('{token}')
            WHERE namespace = 'omics'
            """,
            phase4_pg_env,
        )
    )
    assert nav_count == len(SEMANTIC_CATALOG)

    study_entity_id = int(
        _psql(
            "SELECT id FROM portal.semantic_entity WHERE namespace = 'omics' AND code = 'study'",
            phase4_pg_env,
        )
    )
    actions_row = _psql(
        f"""
        SELECT action_name, method_name, class_name, (params_schema->'properties' ? 'request_json')::text
        FROM portal.sp_session_list_semantic_action_bindings('{token}', {study_entity_id})
        WHERE action_name = 'study.request_start'
        """,
        phase4_pg_env,
    )
    assert actions_row == "study.request_start|request_study_start|omics/Study|false"


def test_pg_guided_workflow_from_study(phase4_pg_env: dict[str, str]) -> None:
    token = phase4_pg_env["PHASE4_SESSION_TOKEN"]
    generated_json = _psql(
        f"""
        SELECT portal.sp_session_generate_guided_workflow(
          '{token}', 'omics', 'study', NULL, 3
        )::text
        """,
        phase4_pg_env,
    )
    payload = json.loads(generated_json)
    assert payload.get("workflowVersionId") or payload.get("workflow_version_id")
    assert "external_id" not in generated_json
    assert "year_born" not in generated_json
    assert "request_json" not in generated_json

    started_json = _psql(
        f"""
        SELECT portal.sp_session_start_guided_workflow(
          '{token}', 'omics', 'study', NULL, '{{}}'::jsonb, 3
        )::text
        """,
        phase4_pg_env,
    )
    started = json.loads(started_json)
    assert started.get("workflow_instance_id") is not None
    step_kinds = {s.get("stepKind") for s in started.get("plan", {}).get("steps", [])}
    assert {"entity_form", "branch_switch", "foreach_children", "relation_link", "action_invoke", "wait_event"} <= step_kinds


def test_pg_entity_dashboard_bindings_and_data(phase4_pg_env: dict[str, str]) -> None:
    token = phase4_pg_env["PHASE4_SESSION_TOKEN"]
    for entity_code, expected_key in (
        ("study", "omics_study_operations"),
        ("lab_batch", "omics_lab_batch_operations"),
        ("sequencing_run", "omics_sequencing_run_operations"),
        ("alignment_result", "omics_alignment_result_operations"),
    ):
        row = _psql(
            f"""
            SELECT template_key, refresh_mode, show_live_monitor::text, show_results_panel::text
            FROM portal.sp_session_list_entity_dashboard_templates('{token}', 'omics', '{entity_code}')
            WHERE template_key = '{expected_key}'
            """,
            phase4_pg_env,
        )
        assert row == f"{expected_key}|sse|true|true"

        dash_json = _psql(
            f"""
            SELECT portal.sp_session_get_entity_dashboard_data(
              '{token}', 'omics', '{entity_code}', NULL, NULL, 25
            )::text
            """,
            phase4_pg_env,
        )
        dash = json.loads(dash_json)
        assert dash.get("entityCode") == entity_code
        assert dash.get("activeTemplate", {}).get("templateKey") == expected_key
        assert dash.get("activeTemplate", {}).get("refreshMode") == "sse"
        assert "external_id" not in dash_json
        assert "year_born" not in dash_json


def test_pg_legacy_entities_return_meta_object_id_and_register_meta_key(
    phase4_pg_env: dict[str, str],
) -> None:
    legacy_codes = ("customer", "disease", "institution", "lab_batch", "patient", "sample")
    registered = _psql(
        """
        SELECT string_agg(e.code || ':' || a.code || ':' || a.column_name || ':' || a.json_type || ':' || a.role, ',' ORDER BY e.code)
        FROM portal.semantic_attribute a
        JOIN portal.semantic_entity e ON e.id = a.entity_id
        WHERE e.namespace = 'omics' AND a.role = 'meta_key'
        """,
        phase4_pg_env,
    )
    expected = ",".join(f"{code}:meta_object_id:meta_object_id:integer:meta_key" for code in legacy_codes)
    assert registered == expected

    # Insert one unmapped row per legacy table, verify meta_object_id is NULL,
    # then mirror each into Meta and verify the list function returns the Meta object ID.
    suffix = uuid.uuid4().hex[:8]
    user_id = int(_psql('SELECT "ID" FROM "RBAC"."Users" ORDER BY "ID" LIMIT 1', phase4_pg_env))
    org_id = int(_psql('SELECT "ID" FROM portal."Organizations" ORDER BY "ID" LIMIT 1', phase4_pg_env))

    inst_id = int(
        _psql(
            f"""INSERT INTO portal."Institutions" ("Name") VALUES ('mk-inst-{suffix}') RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    cust_id = int(
        _psql(
            f"""INSERT INTO portal."Customers" ("Name", "OrganizationID") VALUES ('mk-cust-{suffix}', {org_id}) RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    dis_id = int(
        _psql(
            f"""INSERT INTO portal."Diseases" ("Name") VALUES ('mk-dis-{suffix}') RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    pat_id = int(
        _psql(
            f"""INSERT INTO portal."Patients" ("Name", "InstitutionID") VALUES ('MKP-A{suffix[:4].upper()}-B{suffix[4:].upper()}', {inst_id}) RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    samp_id = int(
        _psql(
            f"""INSERT INTO portal."Samples" ("PatientID", "CustomerID", "DiseaseID", "SampleName")
                VALUES ({pat_id}, {cust_id}, {dis_id}, 'mk-samp-{suffix}') RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    lab_id = int(
        _psql(
            f"""INSERT INTO portal."Labs" ("Name") VALUES ('mk-lab-{suffix}') RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    batch_id = int(
        _psql(
            f"""INSERT INTO portal."Batches" ("Name", "LabID") VALUES ('mk-batch-{suffix}', {lab_id}) RETURNING "ID" """,
            phase4_pg_env,
        )
    )

    checks = (
        ("fn_semantic_institution_list", "institution_id", inst_id, "sp_meta_mirror_institution"),
        ("fn_semantic_customer_list", "customer_id", cust_id, "sp_meta_mirror_customer"),
        ("fn_semantic_disease_list", "disease_id", dis_id, "sp_meta_mirror_disease"),
        ("fn_semantic_patient_list", "patient_id", pat_id, "sp_meta_mirror_patient"),
        ("fn_semantic_sample_list", "sample_id", samp_id, "sp_meta_mirror_sample"),
        ("fn_semantic_lab_batch_list", "lab_batch_id", batch_id, "sp_meta_mirror_lab_batch"),
    )
    for fn_name, id_col, row_id, mirror_fn in checks:
        before = _psql(
            f"""
            SELECT COALESCE(meta_object_id::text, 'NULL')
            FROM omics_clinical.{fn_name}({user_id}, '{{}}'::jsonb, 500)
            WHERE {id_col} = {row_id}
            """,
            phase4_pg_env,
        )
        assert before == "NULL", f"{fn_name} expected NULL before mirror, got {before!r}"

        mirrored_obj_id = int(
            _psql(f"SELECT omics_clinical.{mirror_fn}({row_id})", phase4_pg_env)
        )
        assert mirrored_obj_id > 0

        after = _psql(
            f"""
            SELECT COALESCE(meta_object_id::text, 'NULL')
            FROM omics_clinical.{fn_name}({user_id}, '{{}}'::jsonb, 500)
            WHERE {id_col} = {row_id}
            """,
            phase4_pg_env,
        )
        assert after == str(mirrored_obj_id), (
            f"{fn_name} expected meta_object_id={mirrored_obj_id}, got {after!r}"
        )

    # Verify sp_run_semantic_request accepts `limit` on omics list requests.
    token = phase4_pg_env["PHASE4_SESSION_TOKEN"]
    for req_code in ("omics.customer.list", "omics.disease.list", "omics.study.list"):
        cnt = int(
            _psql(
                f"""
                SELECT count(*)
                FROM portal.sp_run_semantic_request(
                  '{token}', '{req_code}', '1', '{{"limit": 10}}'::jsonb
                )
                """,
                phase4_pg_env,
            )
        )
        assert cnt <= 10


def test_pg_sequencing_run_and_alignment_result_list_text_id_filters(
    phase4_pg_env: dict[str, str],
) -> None:
    """Verify semantic relation columns and filters resolve legacy/internal IDs to Meta object IDs."""
    token = phase4_pg_env["PHASE4_SESSION_TOKEN"]
    suffix = uuid.uuid4().hex[:8]

    run_col_types = _psql(
        """
        SELECT string_agg(a.attname || ':' || format_type(a.atttypid, a.atttypmod), ',' ORDER BY a.attname)
        FROM pg_attribute a
        WHERE a.attrelid = '"Meta"."VOmicsSequencingRun"'::regclass
          AND a.attname IN ('lab_batch_id', 'sample_id', 'study_id')
          AND NOT a.attisdropped
        """,
        phase4_pg_env,
    )
    assert run_col_types == "lab_batch_id:text,sample_id:text,study_id:text"

    aln_col_types = _psql(
        """
        SELECT string_agg(a.attname || ':' || format_type(a.atttypid, a.atttypmod), ',' ORDER BY a.attname)
        FROM pg_attribute a
        WHERE a.attrelid = '"Meta"."VOmicsAlignmentResult"'::regclass
          AND a.attname IN ('sample_id', 'sequencing_run_id', 'study_id')
          AND NOT a.attisdropped
        """,
        phase4_pg_env,
    )
    assert aln_col_types == "sample_id:text,sequencing_run_id:text,study_id:text"

    org_id = int(_psql('SELECT "ID" FROM portal."Organizations" ORDER BY "ID" LIMIT 1', phase4_pg_env))
    scope_id = int(
        _psql(
            """SELECT "ScopeID" FROM "RBAC"."Scopes" WHERE "ScopeType" = 'organization' LIMIT 1""",
            phase4_pg_env,
        )
    )

    # Build legacy rows and mirror them so every legacy ID differs from its Meta object ID.
    inst_legacy_id = int(
        _psql(
            f"""INSERT INTO portal."Institutions" ("Name") VALUES ('rel-inst-{suffix}') RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    inst_meta_id = int(
        _psql(f"SELECT omics_clinical.sp_meta_mirror_institution({inst_legacy_id})", phase4_pg_env)
    )
    assert inst_legacy_id != inst_meta_id

    cust_legacy_id = int(
        _psql(
            f"""INSERT INTO portal."Customers" ("Name", "OrganizationID") VALUES ('rel-cust-{suffix}', {org_id}) RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    cust_meta_id = int(
        _psql(f"SELECT omics_clinical.sp_meta_mirror_customer({cust_legacy_id})", phase4_pg_env)
    )
    assert cust_legacy_id != cust_meta_id

    parent_dis_legacy_id = int(
        _psql(
            f"""INSERT INTO portal."Diseases" ("Name") VALUES ('rel-pdis-{suffix}') RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    parent_dis_meta_id = int(
        _psql(f"SELECT omics_clinical.sp_meta_mirror_disease({parent_dis_legacy_id})", phase4_pg_env)
    )
    assert parent_dis_legacy_id != parent_dis_meta_id

    child_dis_legacy_id = int(
        _psql(
            f"""INSERT INTO portal."Diseases" ("Name", "ParentID") VALUES ('rel-cdis-{suffix}', {parent_dis_legacy_id}) RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    child_dis_meta_id = int(
        _psql(f"SELECT omics_clinical.sp_meta_mirror_disease({child_dis_legacy_id})", phase4_pg_env)
    )
    assert child_dis_legacy_id != child_dis_meta_id

    pat_legacy_id = int(
        _psql(
            f"""INSERT INTO portal."Patients" ("Name", "InstitutionID") VALUES ('RELP-A{suffix[:4].upper()}-B{suffix[4:].upper()}', {inst_legacy_id}) RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    pat_meta_id = int(
        _psql(f"SELECT omics_clinical.sp_meta_mirror_patient({pat_legacy_id})", phase4_pg_env)
    )
    assert pat_legacy_id != pat_meta_id

    samp_legacy_id = int(
        _psql(
            f"""INSERT INTO portal."Samples" ("PatientID", "CustomerID", "DiseaseID", "SampleName")
                VALUES ({pat_legacy_id}, {cust_legacy_id}, {child_dis_legacy_id}, 'rel-samp-{suffix}') RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    samp_meta_id = int(
        _psql(f"SELECT omics_clinical.sp_meta_mirror_sample({samp_legacy_id})", phase4_pg_env)
    )
    assert samp_legacy_id != samp_meta_id

    lab_id = int(
        _psql(
            f"""INSERT INTO portal."Labs" ("Name") VALUES ('rel-lab-{suffix}') RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    batch_legacy_id = int(
        _psql(
            f"""INSERT INTO portal."Batches" ("Name", "LabID") VALUES ('rel-batch-{suffix}', {lab_id}) RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    batch_meta_id = int(
        _psql(f"SELECT omics_clinical.sp_meta_mirror_lab_batch({batch_legacy_id})", phase4_pg_env)
    )
    assert batch_legacy_id != batch_meta_id

    study_row_id = int(
        _psql(
            f"""
            INSERT INTO cfg.study (study_id, name, version, status, content_hash, document_json)
            VALUES (
              'rel-study-{suffix}',
              'Rel Study {suffix}',
              '1.0.0',
              'published',
              md5('rel-study-{suffix}'),
              '{{"description": "Meta relation test study"}}'::jsonb
            )
            RETURNING id
            """,
            phase4_pg_env,
        )
    )
    study_meta_id = int(
        _psql(
            f"SELECT omics_clinical.sp_meta_mirror_study({study_row_id}, {scope_id})",
            phase4_pg_env,
        )
    )
    assert study_row_id != study_meta_id

    # Set customer_id on omics/Study using the legacy customer ID to verify Meta resolution.
    _psql(
        f"""
        SELECT "Meta".sp_obj_update(
          {study_meta_id},
          (
            SELECT ov."Data"
            FROM "Meta"."ObjValues" ov
            JOIN "Meta"."Classes" c ON c."ID" = ov."ClassID"
            WHERE ov."ObjID" = {study_meta_id} AND c."Name" = 'omics/Study'
            LIMIT 1
          )
          || jsonb_build_object('Label', 'Rel Study {suffix}', 'customer_id', {cust_legacy_id})
        )
        """,
        phase4_pg_env,
    )

    run_source_ne_id = 7001
    run_obj_id = int(
        _psql(
            f"""
            SELECT "Meta".sp_obj_insert(
              (SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = 'omics/SequencingRun' LIMIT 1),
              jsonb_build_object(
                'Label', 'sr-run-{suffix}',
                'source_node_execution_id', {run_source_ne_id},
                'workflow_instance_id', 8001,
                'sample_name', 'rel-samp-{suffix}',
                'sample_id', {samp_legacy_id},
                'study_id', {study_row_id},
                'lab_batch_id', {batch_legacy_id},
                'run_accession', 'SRR-{suffix}',
                'fastq_count', 2,
                'ingested_at_utc', '2026-12-14T00:00:00Z'
              )
            )
            """,
            phase4_pg_env,
        )
    )
    assert run_obj_id > 0 and run_obj_id != run_source_ne_id
    _psql(
        f"""
        INSERT INTO omics_clinical.wf_meta_object_link (
          source_node_execution_id, class_name, meta_obj_id, doc_sha256
        )
        VALUES ({run_source_ne_id}, 'omics/SequencingRun', {run_obj_id}, md5('sr-run-{suffix}'))
        """,
        phase4_pg_env,
    )

    aln_obj_id = int(
        _psql(
            f"""
            SELECT "Meta".sp_obj_insert(
              (SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = 'omics/AlignmentResult' LIMIT 1),
              jsonb_build_object(
                'Label', 'sr-aln-{suffix}',
                'source_node_execution_id', 7002,
                'workflow_instance_id', 8002,
                'sample_name', 'rel-samp-{suffix}',
                'sample_id', {samp_legacy_id},
                'study_id', {study_row_id},
                'sequencing_run_id', {run_source_ne_id},
                'aligner_action', 'align.bwa_mem2',
                'align_engine', 'bwa-mem2',
                'bam_path', '/tmp/sr-{suffix}.bam',
                'output_dir', '/tmp/sr-{suffix}',
                'qc_metrics_path', '/tmp/sr-{suffix}.qc.json',
                'completed_at_utc', '2026-12-14T00:05:00Z'
              )
            )
            """,
            phase4_pg_env,
        )
    )
    assert aln_obj_id > 0

    def _run_req(req_code: str, params: Mapping[str, object]) -> list[dict[str, object]]:
        params_json = json.dumps(params)
        raw = _psql(
            f"""
            SELECT COALESCE(json_agg(r.row_json), '[]'::json)::text
            FROM portal.sp_run_semantic_request(
              '{token}', '{req_code}', '1', '{params_json}'::jsonb
            ) AS r(row_json)
            """,
            phase4_pg_env,
        )
        parsed: object = json.loads(raw)
        assert isinstance(parsed, list)
        return [item for item in parsed if isinstance(item, dict)]

    # 1. omics.sequencing_run.list returns and filters by Meta object IDs (not legacy IDs)
    run_rows = [r for r in _run_req("omics.sequencing_run.list", {}) if r["sequencing_run_id"] == run_obj_id]
    assert len(run_rows) == 1
    assert run_rows[0]["study_id"] == study_meta_id
    assert run_rows[0]["sample_id"] == samp_meta_id
    assert run_rows[0]["lab_batch_id"] == batch_meta_id

    for meta_params in (
        {"study_id": study_meta_id},
        {"sample_id": samp_meta_id},
        {"lab_batch_id": batch_meta_id},
    ):
        matched = [r for r in _run_req("omics.sequencing_run.list", meta_params) if r["sequencing_run_id"] == run_obj_id]
        assert len(matched) == 1, f"sequencing_run.list failed for Meta filter {meta_params}"

    for legacy_params in (
        {"study_id": study_row_id},
        {"sample_id": samp_legacy_id},
        {"lab_batch_id": batch_legacy_id},
    ):
        matched = [r for r in _run_req("omics.sequencing_run.list", legacy_params) if r["sequencing_run_id"] == run_obj_id]
        assert matched == [], f"sequencing_run.list should not match legacy filter {legacy_params}"

    # 2. omics.alignment_result.list returns and filters by Meta object IDs (not source_node_execution_id / legacy IDs)
    aln_rows = [r for r in _run_req("omics.alignment_result.list", {}) if r["alignment_result_id"] == aln_obj_id]
    assert len(aln_rows) == 1
    assert aln_rows[0]["study_id"] == study_meta_id
    assert aln_rows[0]["sample_id"] == samp_meta_id
    assert aln_rows[0]["sequencing_run_id"] == run_obj_id

    for meta_params in (
        {"study_id": study_meta_id},
        {"sample_id": samp_meta_id},
        {"sequencing_run_id": run_obj_id},
    ):
        matched = [r for r in _run_req("omics.alignment_result.list", meta_params) if r["alignment_result_id"] == aln_obj_id]
        assert len(matched) == 1, f"alignment_result.list failed for Meta filter {meta_params}"

    for legacy_params in (
        {"study_id": study_row_id},
        {"sample_id": samp_legacy_id},
        {"sequencing_run_id": run_source_ne_id},
    ):
        matched = [r for r in _run_req("omics.alignment_result.list", legacy_params) if r["alignment_result_id"] == aln_obj_id]
        assert matched == [], f"alignment_result.list should not match legacy filter {legacy_params}"

    # 3. omics.study.list returns and filters customer_id by Customer Meta object ID
    study_rows = [r for r in _run_req("omics.study.list", {}) if r["study_id"] == study_meta_id]
    assert len(study_rows) == 1
    assert study_rows[0]["cfg_study_row_id"] == study_row_id
    assert study_rows[0]["customer_id"] == cust_meta_id
    assert [r["study_id"] for r in _run_req("omics.study.list", {"customer_id": cust_meta_id}) if r["study_id"] == study_meta_id] == [study_meta_id]
    assert [r["study_id"] for r in _run_req("omics.study.list", {"customer_id": cust_legacy_id}) if r["study_id"] == study_meta_id] == []

    # 4. omics.sample.list, omics.patient.list, omics.disease.list return and filter by target Meta object IDs
    sample_rows = [r for r in _run_req("omics.sample.list", {}) if r["sample_id"] == samp_legacy_id]
    assert len(sample_rows) == 1
    assert sample_rows[0]["patient_id"] == pat_meta_id
    assert sample_rows[0]["customer_id"] == cust_meta_id
    assert sample_rows[0]["disease_id"] == child_dis_meta_id
    for meta_params in (
        {"patient_id": pat_meta_id},
        {"customer_id": cust_meta_id},
        {"disease_id": child_dis_meta_id},
    ):
        matched = [r for r in _run_req("omics.sample.list", meta_params) if r["sample_id"] == samp_legacy_id]
        assert len(matched) == 1, f"sample.list failed for Meta filter {meta_params}"
    for legacy_params in (
        {"patient_id": pat_legacy_id},
        {"customer_id": cust_legacy_id},
        {"disease_id": child_dis_legacy_id},
    ):
        matched = [r for r in _run_req("omics.sample.list", legacy_params) if r["sample_id"] == samp_legacy_id]
        assert matched == [], f"sample.list should not match legacy filter {legacy_params}"

    patient_rows = [r for r in _run_req("omics.patient.list", {}) if r["patient_id"] == pat_legacy_id]
    assert len(patient_rows) == 1
    assert patient_rows[0]["institution_id"] == inst_meta_id
    assert [r["patient_id"] for r in _run_req("omics.patient.list", {"institution_id": inst_meta_id}) if r["patient_id"] == pat_legacy_id] == [pat_legacy_id]
    assert [r["patient_id"] for r in _run_req("omics.patient.list", {"institution_id": inst_legacy_id}) if r["patient_id"] == pat_legacy_id] == []

    disease_rows = [r for r in _run_req("omics.disease.list", {}) if r["disease_id"] == child_dis_legacy_id]
    assert len(disease_rows) == 1
    assert disease_rows[0]["parent_id"] == parent_dis_meta_id
    assert [r["disease_id"] for r in _run_req("omics.disease.list", {"parent_id": parent_dis_meta_id}) if r["disease_id"] == child_dis_legacy_id] == [child_dis_legacy_id]
    assert [r["disease_id"] for r in _run_req("omics.disease.list", {"parent_id": parent_dis_legacy_id}) if r["disease_id"] == child_dis_legacy_id] == []

    # 5. Unresolvable / unmirrored relations must return NULL, never legacy/internal IDs
    unmirrored_inst = int(
        _psql(
            f"""INSERT INTO portal."Institutions" ("Name") VALUES ('unmir-inst-{suffix}') RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    unmirrored_pat = int(
        _psql(
            f"""INSERT INTO portal."Patients" ("Name", "InstitutionID") VALUES ('UNMP-A{suffix[:4].upper()}-B{suffix[4:].upper()}', {unmirrored_inst}) RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    unmirrored_dis = int(
        _psql(
            f"""INSERT INTO portal."Diseases" ("Name") VALUES ('unmir-dis-{suffix}') RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    unmirrored_samp = int(
        _psql(
            f"""INSERT INTO portal."Samples" ("PatientID", "DiseaseID", "SampleName")
                VALUES ({unmirrored_pat}, {unmirrored_dis}, 'unmir-samp-{suffix}') RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    unmirrored_batch = int(
        _psql(
            f"""INSERT INTO portal."Batches" ("Name", "LabID") VALUES ('unmir-batch-{suffix}', {lab_id}) RETURNING "ID" """,
            phase4_pg_env,
        )
    )
    unmirrored_study = int(
        _psql(
            f"""
            INSERT INTO cfg.study (study_id, name, version, status, content_hash, document_json)
            VALUES ('unmir-study-{suffix}', 'Unmir Study {suffix}', '1.0.0', 'draft', md5('unmir-study-{suffix}'), '{{}}'::jsonb)
            RETURNING id
            """,
            phase4_pg_env,
        )
    )
    unmirrored_run_obj_id = int(
        _psql(
            f"""
            SELECT "Meta".sp_obj_insert(
              (SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = 'omics/SequencingRun' LIMIT 1),
              jsonb_build_object(
                'Label', 'unmir-run-{suffix}',
                'source_node_execution_id', 99001,
                'workflow_instance_id', 99002,
                'sample_name', 'unmir-samp-{suffix}',
                'sample_id', {unmirrored_samp},
                'study_id', {unmirrored_study},
                'lab_batch_id', {unmirrored_batch},
                'run_accession', 'SRR-UNM-{suffix}',
                'fastq_count', 1,
                'ingested_at_utc', '2026-12-14T00:10:00Z'
              )
            )
            """,
            phase4_pg_env,
        )
    )
    unmirrored_aln_obj_id = int(
        _psql(
            f"""
            SELECT "Meta".sp_obj_insert(
              (SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = 'omics/AlignmentResult' LIMIT 1),
              jsonb_build_object(
                'Label', 'unmir-aln-{suffix}',
                'source_node_execution_id', 99003,
                'workflow_instance_id', 99004,
                'sample_name', 'unmir-samp-{suffix}',
                'sample_id', {unmirrored_samp},
                'study_id', {unmirrored_study},
                'sequencing_run_id', 998877,
                'aligner_action', 'align.bwa_mem2',
                'align_engine', 'bwa-mem2',
                'completed_at_utc', '2026-12-14T00:15:00Z'
              )
            )
            """,
            phase4_pg_env,
        )
    )

    unmir_run_rows = [r for r in _run_req("omics.sequencing_run.list", {}) if r["sequencing_run_id"] == unmirrored_run_obj_id]
    assert len(unmir_run_rows) == 1
    assert unmir_run_rows[0]["study_id"] is None
    assert unmir_run_rows[0]["sample_id"] is None
    assert unmir_run_rows[0]["lab_batch_id"] is None

    unmir_aln_rows = [r for r in _run_req("omics.alignment_result.list", {}) if r["alignment_result_id"] == unmirrored_aln_obj_id]
    assert len(unmir_aln_rows) == 1
    assert unmir_aln_rows[0]["study_id"] is None
    assert unmir_aln_rows[0]["sample_id"] is None
    assert unmir_aln_rows[0]["sequencing_run_id"] is None

    unmir_pat_rows = [r for r in _run_req("omics.patient.list", {}) if r["patient_id"] == unmirrored_pat]
    assert len(unmir_pat_rows) == 1
    assert unmir_pat_rows[0]["institution_id"] is None

    unmir_samp_rows = [r for r in _run_req("omics.sample.list", {}) if r["sample_id"] == unmirrored_samp]
    assert len(unmir_samp_rows) == 1
    assert unmir_samp_rows[0]["patient_id"] is None
    assert unmir_samp_rows[0]["disease_id"] is None


