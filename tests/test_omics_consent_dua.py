"""HIPAA Phase B tests for O21 (Patient Code), O24/O13 (classification & read audit), O12 (Consent/DUA), and O23 (Institution Code Attestation)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from goliath_omics.seed.meta_classes import (
    CLINICAL_FIELD_SENSITIVITY,
    META_CLASS_SPECS,
    READ_AUDITED_CLASSES,
)
from goliath_omics.seed.semantic_catalog import AUDIT_OBJECT_ID_KEYS
from goliath_omics.semantic.models import PatientRow, PatientUpdatePayload, PatientWritePayload
from ops.study_start_queue import assert_study_authorized, check_study_authorization

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = REPO_ROOT / "database/schema"
LEGACY_SQL_DIR = REPO_ROOT / "workflow_engine/sql_pg"
COMMITTED_CATALOG = REPO_ROOT / "schemas/semantic/catalog.json"


# ---------------------------------------------------------------------------
# Static & unit tests (always run, no PostgreSQL required)
# ---------------------------------------------------------------------------


def test_phase_b_schema_files_registered_and_symlinked() -> None:
    order_text = (REPO_ROOT / "scripts/domain_schema_order.sh").read_text(encoding="utf-8")
    for canonical, legacy in (
        ("23_omics_field_sensitivity_and_audit.sql", "omics_field_sensitivity_and_audit.sql"),
        ("24_omics_identifier_code_policy.sql", "omics_identifier_code_policy.sql"),
        ("25_omics_consent_and_dua.sql", "omics_consent_and_dua.sql"),
    ):
        assert (SCHEMA_DIR / canonical).is_file(), f"missing {canonical}"
        assert canonical in order_text, f"{canonical} missing from domain_schema_order.sh"
        assert legacy in order_text, f"{legacy} missing from domain_schema_order.sh"
        link = LEGACY_SQL_DIR / legacy
        assert link.is_symlink(), f"{link} must be a symlink"
        assert link.resolve() == (SCHEMA_DIR / canonical).resolve()


def test_o21_patient_code_labels_in_meta_models_and_catalog() -> None:
    patient_spec = next(s for s in META_CLASS_SPECS if s["class_name"] == "omics/Patient")
    name_field = next(f for f in patient_spec["fields"] if f["name"] == "name")
    assert name_field["display_name"] == "Patient Code"
    assert "Patient Code" in name_field["description"]
    assert "never a person's name" in name_field["description"]

    for model_cls in (PatientRow, PatientWritePayload, PatientUpdatePayload):
        schema = model_cls.model_json_schema()
        prop = schema["properties"]["name"]
        assert prop["title"] == "Patient Code"
        assert "never a person's name" in prop["description"]

    committed = json.loads(COMMITTED_CATALOG.read_text(encoding="utf-8"))
    patient_entity = committed["entities"]["omics.patient"]
    row_name_prop = patient_entity["row_schema"]["properties"]["name"]
    assert row_name_prop["title"] == "Patient Code"


def test_o24_clinical_field_sensitivity_classification() -> None:
    expected_patient_fields = {"name", "external_id", "year_born", "sex", "race", "ethnicity"}
    expected_sample_fields = {"sample_name", "age", "bmi", "stage"}
    expected_restricted = {("omics/Patient", "external_id"), ("omics/Patient", "year_born")}

    patient_fields = {f for (c, f) in CLINICAL_FIELD_SENSITIVITY if c == "omics/Patient"}
    sample_fields = {f for (c, f) in CLINICAL_FIELD_SENSITIVITY if c == "omics/Sample"}
    assert expected_patient_fields <= patient_fields
    assert expected_sample_fields <= sample_fields

    for (cls_name, field_name), level in CLINICAL_FIELD_SENSITIVITY.items():
        assert cls_name.startswith("omics/"), f"must not classify platform class {cls_name}"
        if (cls_name, field_name) in expected_restricted:
            assert level == "restricted", f"{cls_name}.{field_name} must be 'restricted' (O11 G1)"
        else:
            assert level == "sensitive", f"{cls_name}.{field_name} must be 'sensitive'"

    assert set(READ_AUDITED_CLASSES) >= {"omics/Patient", "omics/Sample"}
    assert all(c.startswith("omics/") for c in READ_AUDITED_CLASSES)


def test_o13_audit_object_id_keys_bound_for_clinical_entities() -> None:
    assert AUDIT_OBJECT_ID_KEYS["patient"] == "patient_id"
    assert AUDIT_OBJECT_ID_KEYS["sample"] == "sample_id"


def test_o22_rejection_log_never_stores_raw_rejected_value() -> None:
    sql_text = (SCHEMA_DIR / "24_omics_identifier_code_policy.sql").read_text(encoding="utf-8")
    assert "identifier_code_rejection_log" in sql_text
    assert "rule_hit" in sql_text
    assert "raw_value" not in sql_text
    assert "rejected_value" not in sql_text


def test_phase_b_sql_meta_methods_use_valid_impl_kind() -> None:
    for name in (
        "23_omics_field_sensitivity_and_audit.sql",
        "24_omics_identifier_code_policy.sql",
        "25_omics_consent_and_dua.sql",
    ):
        sql_text = (SCHEMA_DIR / name).read_text(encoding="utf-8")
        assert "'sql_function'" not in sql_text, f"{name} must use allowed CK_Meta_Methods_ImplKind value 'sql'"


def test_o12_study_start_authorization_gate_refuses_expired_dua_and_withdrawn_consent() -> None:
    for reason in ("dua_missing", "dua_expired", "dua_use_not_permitted", "consent_missing", "consent_withdrawn"):
        db = MagicMock()
        db._fetch_one.return_value = {"auth_result": {"authorized": False, "reason_code": reason}}
        res = check_study_authorization(db, 42, subject_codes=["TST-0000-0001"])
        assert res["authorized"] is False
        assert res["reason_code"] == reason
        with pytest.raises(PermissionError, match=f"study_authorization_refused:{reason}"):
            assert_study_authorized(db, 42, subject_codes=["TST-0000-0001"])

    db_ok = MagicMock()
    db_ok._fetch_one.return_value = {"auth_result": {"authorized": True, "reason_code": "ok"}}
    assert_study_authorized(db_ok, 42, subject_codes=["TST-0000-0001"], required_use="research_methylation")


# ---------------------------------------------------------------------------
# PostgreSQL integration tests (run in CI with Postgres 18/19)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def pg_phase_b_env():
    from shutil import which

    if not which("psql"):
        pytest.skip("psql not installed")
    app_sql = Path(
        os.environ.get(
            "GOLIATH_APP_SQL_DIR",
            REPO_ROOT / "_goliathapp" / "workflow_engine" / "sql_pg",
        )
    )
    omics_apply = REPO_ROOT / "workflow_engine/sql_pg/apply_schema.sh"
    if not (app_sql / "apply_schema.sh").is_file() or not omics_apply.is_file():
        pytest.skip("schema apply scripts missing")
    env = os.environ.copy()
    env.setdefault("PGHOST", os.environ.get("POSTGRES_HOST", "localhost"))
    env.setdefault("PGPORT", os.environ.get("POSTGRES_PORT", "5432"))
    env.setdefault("PGUSER", os.environ.get("POSTGRES_USER", "postgres"))
    env.setdefault("PGDATABASE", os.environ.get("POSTGRES_DB", "goliath_omics_phase_b_test"))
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
    subprocess.run(["bash", str(app_sql / "apply_schema.sh")], env=env, check=True, cwd=str(app_sql))
    subprocess.run(["bash", str(omics_apply)], env=env, check=True, cwd=str(omics_apply.parent))
    subprocess.run(
        [sys.executable, "-m", "goliath_omics.seed.meta_classes"],
        env=env,
        check=True,
        cwd=str(REPO_ROOT),
    )
    # Re-apply 23_* after meta_classes seed to verify idempotency.
    subprocess.run(
        ["psql", "-q", "-v", "ON_ERROR_STOP=1", "-f", str(SCHEMA_DIR / "23_omics_field_sensitivity_and_audit.sql")],
        env=env,
        check=True,
    )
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


def test_pg_o24_o13_sensitivity_audit_reads_and_object_id_key(pg_phase_b_env: dict[str, str]) -> None:
    env = pg_phase_b_env
    restricted_fields = _psql(
        """
        SELECT string_agg(c."Name" || '.' || f."Name", ',' ORDER BY c."Name", f."Name")
        FROM "Meta"."Fields" f
        JOIN "Meta"."Classes" c ON c."ID" = f."ClassID"
        WHERE c."Name" LIKE 'omics/%' AND f."Sensitivity" = 'restricted'
        """,
        env,
    )
    assert restricted_fields == "omics/Patient.external_id,omics/Patient.year_born"

    sensitive_count = _psql(
        """
        SELECT count(*)
        FROM "Meta"."Fields" f
        JOIN "Meta"."Classes" c ON c."ID" = f."ClassID"
        WHERE c."Name" IN ('omics/Patient', 'omics/Sample')
          AND f."Sensitivity" = 'sensitive'
        """,
        env,
    )
    assert int(sensitive_count) >= 8

    audit_classes = _psql(
        """
        SELECT count(*)
        FROM "Meta"."Classes"
        WHERE "Name" IN ('omics/Patient', 'omics/Sample')
          AND "AuditReads" = true
        """,
        env,
    )
    assert int(audit_classes) == 2

    key_patient = _psql(
        "SELECT audit_object_id_key FROM portal.semantic_entity WHERE namespace = 'omics' AND code = 'patient'",
        env,
    )
    assert key_patient == "patient_id"


def test_pg_o22_o23_patient_validation_and_institution_attestation(pg_phase_b_env: dict[str, str]) -> None:
    env = pg_phase_b_env
    # Non-digit separator guarantees patient codes can never hit reject_mrn_digit_run (6+ consecutive digits).
    suffix = f"{uuid.uuid4().hex[:3]}X{uuid.uuid4().hex[:3]}".upper()
    inst_id = int(
        _psql(
            f"""INSERT INTO portal."Institutions" ("Name") VALUES ('INST-{suffix}') RETURNING "ID" """,
            env,
        )
    )

    # O23: unattested institution must be refused with distinct error.
    with pytest.raises(RuntimeError, match="institution_code_attestation_required"):
        _psql(
            f"""SELECT omics_clinical.fn_semantic_patient_create(1, '{{"name": "TST-{suffix}", "institution_id": {inst_id}}}'::jsonb)""",
            env,
        )

    # O23: attest institution.
    sha = "a" * 64
    att_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_institution_code_attest(
              {inst_id}, 1, 'v1', true, true, true, now() + interval '180 days', '{sha}'
            )
            """,
            env,
        )
    )
    assert att_id > 0

    # O22: planted PHI values must be refused and rejection log records rule_hit only.
    for bad_val, rule in (
        ("Jane Doe", "reject_personal_name"),
        ("123-45-6789", "reject_ssn"),
        ("555-867-5309", "reject_phone"),
        ("user@example.org", "reject_email"),
        ("1985-04-12", "reject_date"),
        ("MRN123456", "reject_mrn_digit_run"),
    ):
        with pytest.raises(RuntimeError, match=f"identifier_code_rejected:{rule}"):
            _psql(
                f"""SELECT omics_clinical.fn_semantic_patient_create(1, '{{"name": "{bad_val}", "institution_id": {inst_id}}}'::jsonb)""",
                env,
            )

    # Conforming code succeeds.
    row = _psql(
        f"""
        SELECT (r).patient_id, (r).name
        FROM (SELECT omics_clinical.fn_semantic_patient_create(1, '{{"name": "TST-{suffix}", "institution_id": {inst_id}}}'::jsonb) AS r) q
        """,
        env,
    )
    pid, pname = row.split("|")
    assert int(pid) > 0
    assert pname == f"TST-{suffix}"

    # O23: withdrawing attestation blocks new intake and opens a review.
    review_id = int(
        _psql(
            f"SELECT omics_clinical.sp_institution_code_attestation_withdraw({att_id}, 1, 'policy_review')",
            env,
        )
    )
    assert review_id > 0
    with pytest.raises(RuntimeError, match="institution_code_attestation_required"):
        _psql(
            f"""SELECT omics_clinical.fn_semantic_patient_create(1, '{{"name": "TST-B{suffix}", "institution_id": {inst_id}}}'::jsonb)""",
            env,
        )


def test_pg_o12_consent_and_dua_lifecycle(pg_phase_b_env: dict[str, str]) -> None:
    env = pg_phase_b_env
    hex_part = uuid.uuid4().hex[:6].upper()
    suffix = f"{hex_part[:3]}X{hex_part[3:]}"
    inst_id = int(
        _psql(
            f"""INSERT INTO portal."Institutions" ("Name") VALUES ('DUA-INST-{suffix}') RETURNING "ID" """,
            env,
        )
    )
    study_id = 900000 + (int(hex_part, 16) % 90000)
    subj = f"TST-{suffix}"
    sha = "b" * 64

    # No DUA -> refused.
    res = json.loads(
        _psql(
            f"SELECT omics_clinical.fn_study_check_authorization({study_id}, ARRAY['{subj}']::text[], 'research_methylation')",
            env,
        )
    )
    assert res == {"authorized": False, "reason_code": "dua_missing"}

    # Active DUA, no consent -> consent_missing.
    dua_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_dua_create(
              {study_id}, {inst_id}, ARRAY['research_methylation']::text[],
              true, true, now() - interval '1 day', now() + interval '30 days', '{sha}', 1
            )
            """,
            env,
        )
    )
    assert dua_id > 0
    res = json.loads(
        _psql(
            f"SELECT omics_clinical.fn_study_check_authorization({study_id}, ARRAY['{subj}']::text[], 'research_methylation')",
            env,
        )
    )
    assert res == {"authorized": False, "reason_code": "consent_missing"}

    # Record active consent -> authorized!
    consent_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_consent_attestation_record(
              {study_id}, '{subj}', ARRAY['methylation_analysis']::text[], 1
            )
            """,
            env,
        )
    )
    assert consent_id > 0
    res = json.loads(
        _psql(
            f"SELECT omics_clinical.fn_study_check_authorization({study_id}, ARRAY['{subj}']::text[], 'research_methylation')",
            env,
        )
    )
    assert res == {"authorized": True, "reason_code": "ok"}

    # Withdraw consent -> opens erasure_request and refuses study authorization.
    erasure_id = int(
        _psql(f"SELECT omics_clinical.sp_consent_attestation_withdraw({consent_id}, 1)", env)
    )
    assert erasure_id > 0
    res = json.loads(
        _psql(
            f"SELECT omics_clinical.fn_study_check_authorization({study_id}, ARRAY['{subj}']::text[], 'research_methylation')",
            env,
        )
    )
    assert res == {"authorized": False, "reason_code": "consent_withdrawn"}
