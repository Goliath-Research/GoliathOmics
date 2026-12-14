"""Semantic UI Phase 4: Child-App Adoption tests (relations, G1 redaction, nav/actions, guided workflows, dashboards)."""

from __future__ import annotations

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
            f"""INSERT INTO portal."Patients" ("Name", "InstitutionID") VALUES ('MKP-{suffix.upper()}', {inst_id}) RETURNING "ID" """,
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

    study_filter_id = 91001
    sample_filter_id = 92002
    batch_filter_id = 93003

    run_obj_id = int(
        _psql(
            f"""
            SELECT "Meta".sp_obj_insert(
              (SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = 'omics/SequencingRun' LIMIT 1),
              jsonb_build_object(
                'Label', 'sr-run-{suffix}',
                'source_node_execution_id', 7001,
                'workflow_instance_id', 8001,
                'sample_name', 'sr-sample-{suffix}',
                'sample_id', {sample_filter_id},
                'study_id', {study_filter_id},
                'lab_batch_id', {batch_filter_id},
                'run_accession', 'SRR-{suffix}',
                'fastq_count', 2,
                'ingested_at_utc', '2026-12-14T00:00:00Z'
              )
            )
            """,
            phase4_pg_env,
        )
    )
    assert run_obj_id > 0

    aln_obj_id = int(
        _psql(
            f"""
            SELECT "Meta".sp_obj_insert(
              (SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = 'omics/AlignmentResult' LIMIT 1),
              jsonb_build_object(
                'Label', 'sr-aln-{suffix}',
                'source_node_execution_id', 7002,
                'workflow_instance_id', 8002,
                'sample_name', 'sr-sample-{suffix}',
                'sample_id', {sample_filter_id},
                'study_id', {study_filter_id},
                'sequencing_run_id', {run_obj_id},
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

    run_filter_cases = (
        {},
        {"study_id": study_filter_id},
        {"sample_id": sample_filter_id},
        {"lab_batch_id": batch_filter_id},
    )
    for params in run_filter_cases:
        params_json = json.dumps(params)
        matched_ids = _psql(
            f"""
            SELECT string_agg(r.row_json->>'sequencing_run_id', ',')
            FROM portal.sp_run_semantic_request(
              '{token}', 'omics.sequencing_run.list', '1', '{params_json}'::jsonb
            ) AS r(row_json)
            WHERE (r.row_json->>'sequencing_run_id')::integer = {run_obj_id}
            """,
            phase4_pg_env,
        )
        assert matched_ids == str(run_obj_id), (
            f"omics.sequencing_run.list with {params} expected Meta object ID {run_obj_id}, got {matched_ids!r}"
        )

    aln_filter_cases = (
        {},
        {"study_id": study_filter_id},
        {"sample_id": sample_filter_id},
        {"sequencing_run_id": run_obj_id},
    )
    for params in aln_filter_cases:
        params_json = json.dumps(params)
        matched_ids = _psql(
            f"""
            SELECT string_agg(r.row_json->>'alignment_result_id', ',')
            FROM portal.sp_run_semantic_request(
              '{token}', 'omics.alignment_result.list', '1', '{params_json}'::jsonb
            ) AS r(row_json)
            WHERE (r.row_json->>'alignment_result_id')::integer = {aln_obj_id}
            """,
            phase4_pg_env,
        )
        assert matched_ids == str(aln_obj_id), (
            f"omics.alignment_result.list with {params} expected Meta object ID {aln_obj_id}, got {matched_ids!r}"
        )


