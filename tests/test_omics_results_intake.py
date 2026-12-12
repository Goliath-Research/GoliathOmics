"""HIPAA Phase C (O7) — Results-tier constraints, ClinicalFieldContract, and ResultsIntake.Validate tests."""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from pathlib import Path
from shutil import which

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = REPO_ROOT / "database" / "schema"
LEGACY_SQL_DIR = REPO_ROOT / "workflow_engine" / "sql_pg"

PHASE_C_FILES = (
    ("26_omics_results_intake.sql", "omics_results_intake.sql"),
    ("27_omics_file_kinds_and_deid.sql", "omics_file_kinds_and_deid.sql"),
    ("28_omics_egress_policy.sql", "omics_egress_policy.sql"),
    ("29_omics_history_cleanup.sql", "omics_history_cleanup.sql"),
)


def _safe_code_suffix() -> str:
    """Short unique token guaranteed never to contain 6+ consecutive decimal digits."""
    return f"{uuid.uuid4().hex[:4]}X{uuid.uuid4().hex[:3]}".upper()


# ---------------------------------------------------------------------------
# Static / source-level guardrails (run even without PostgreSQL)
# ---------------------------------------------------------------------------
def test_phase_c_schema_files_registered_and_symlinked() -> None:
    order_text = (REPO_ROOT / "scripts" / "domain_schema_order.sh").read_text(encoding="utf-8")
    apply_text = (LEGACY_SQL_DIR / "apply_schema.sh").read_text(encoding="utf-8")
    for canonical, legacy in PHASE_C_FILES:
        assert (SCHEMA_DIR / canonical).is_file(), f"missing {canonical}"
        assert canonical in order_text, f"{canonical} missing from scripts/domain_schema_order.sh"
        assert legacy in apply_text, f"{legacy} missing from workflow_engine/sql_pg/apply_schema.sh"
        link = LEGACY_SQL_DIR / legacy
        assert link.is_symlink(), f"{link} must be a symlink to database/schema/{canonical}"
        assert link.resolve() == (SCHEMA_DIR / canonical).resolve()


def test_phase_c_sql_meta_methods_use_valid_impl_kind() -> None:
    """All Meta SQL methods must use ImplKind = 'sql', never 'sql_proc'."""
    for canonical, _ in PHASE_C_FILES:
        sql = (SCHEMA_DIR / canonical).read_text(encoding="utf-8")
        assert "'sql_proc'" not in sql, f"{canonical} must use ImplKind 'sql', not 'sql_proc'"
        if '"Meta"."Methods"' in sql:
            assert "'sql'" in sql


def test_o10_clinical_minimum_necessary_doc_exists_and_linked() -> None:
    doc = REPO_ROOT / "docs" / "security" / "clinical-minimum-necessary.md"
    assert doc.is_file()
    text = doc.read_text(encoding="utf-8")
    for token in (
        "tier 1 only",
        "results tier as-is",
        "results tier generalized",
        "dropped",
        "YearBorn",
        "age_capped_90",
        "RawJson",
        "CanonicalJson",
        "Patients",
        "Samples",
        "SamplesProstateCancer",
        "SampleImportRow",
    ):
        assert token in text, f"Expected {token!r} in clinical-minimum-necessary.md"
    assert "clinical-minimum-necessary.md" in (REPO_ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    assert "clinical-minimum-necessary.md" in (
        REPO_ROOT / "docs" / "security" / "hipaa-compliance-plan.md"
    ).read_text(encoding="utf-8")
    assert "clinical-minimum-necessary.md" in (
        REPO_ROOT / "docs" / "security" / "hipaa-status.md"
    ).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# PostgreSQL integration tests for O7
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def pg_phase_c_env():
    if not which("psql"):
        pytest.skip("psql not installed")
    app_sql = Path(
        os.environ.get(
            "GOLIATH_APP_SQL_DIR",
            REPO_ROOT / "_goliathapp" / "workflow_engine" / "sql_pg",
        )
    )
    omics_apply = LEGACY_SQL_DIR / "apply_schema.sh"
    if not (app_sql / "apply_schema.sh").is_file() or not omics_apply.is_file():
        pytest.skip("schema apply scripts missing")
    env = os.environ.copy()
    env.setdefault("PGHOST", os.environ.get("POSTGRES_HOST", "localhost"))
    env.setdefault("PGPORT", os.environ.get("POSTGRES_PORT", "5432"))
    env.setdefault("PGUSER", os.environ.get("POSTGRES_USER", "postgres"))
    env.setdefault("PGDATABASE", os.environ.get("POSTGRES_DB", "goliath_omics_phase_c_test"))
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


def _sql_lit(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def test_pg_o7_contract_columns_meta_classes_and_schema_constraints(pg_phase_c_env: dict[str, str]) -> None:
    env = pg_phase_c_env

    # Verify SafeHarborCategory and RequiredByStudy exist on portal."DiseaseFieldContract"
    cols = _psql(
        """SELECT string_agg(column_name, ',' ORDER BY column_name)
           FROM information_schema.columns
           WHERE table_schema = 'portal' AND table_name = 'DiseaseFieldContract'
             AND column_name IN ('SafeHarborCategory', 'RequiredByStudy')""",
        env,
    )
    assert cols == "RequiredByStudy,SafeHarborCategory"

    # Verify Meta classes and SQL methods (ImplKind = 'sql')
    methods = _psql(
        """SELECT string_agg(c."Name" || '.' || m."Name" || '=' || m."ImplKind", ',' ORDER BY c."Name", m."Name")
           FROM "Meta"."Methods" m
           JOIN "Meta"."Classes" c ON c."ID" = m."ClassID"
           WHERE c."Name" = 'omics/ResultsIntake'""",
        env,
    )
    assert "omics/ResultsIntake.Validate=sql" in methods
    assert "omics/ResultsIntake.WriteBatch=sql" in methods

    # Verify schema CHECK constraint rejects Age > 90 on portal."Samples"
    suffix = _safe_code_suffix()
    inst_id = int(
        _psql(f"""INSERT INTO portal."Institutions" ("Name") VALUES ('O7-Inst-{suffix}') RETURNING "ID" """, env)
    )
    pat_id = int(
        _psql(
            f"""INSERT INTO portal."Patients" ("Name", "InstitutionID")
                VALUES ('PAT-{suffix}', {inst_id}) RETURNING "ID" """,
            env,
        )
    )
    with pytest.raises(RuntimeError, match="ck_samples_age_safe_harbor"):
        _psql(
            f"""INSERT INTO portal."Samples" ("SampleName", "PatientID", "Age")
                VALUES ('S-{suffix}', {pat_id}, 93)""",
            env,
        )

    # Verify schema CHECK constraint accepts Age = 90 (90+ cap) and BMI
    sid = _psql(
        f"""INSERT INTO portal."Samples" ("SampleName", "PatientID", "Age", "BMI")
            VALUES ('S-{suffix}', {pat_id}, 90, 24.5)
            RETURNING "ID" """,
        env,
    )
    assert sid.isdigit()


def test_pg_o7_whole_batch_refusal_and_value_free_ledger(pg_phase_c_env: dict[str, str]) -> None:
    env = pg_phase_c_env
    suffix = _safe_code_suffix()
    study_id = 810000 + (int(uuid.uuid4().hex[:4], 16) % 50000)
    disease_id = int(
        _psql(
            f"""INSERT INTO portal."Diseases" ("Name") VALUES ('O7-Disease-{suffix}') RETURNING "ID" """,
            env,
        )
    )
    # Configure study-required field 'stage' on DiseaseFieldContract
    _psql(
        f"""INSERT INTO portal."DiseaseFieldContract" (
              "DiseaseID", "FieldName", "FieldCaption", "DataType", "IsBaseField",
              "DisplayOrder", "ColumnWidth", "IsVisible", "IsFilterable",
              "FilterOperatorDefault", "FilterEditorKind", "IsSortable", "IsEditable",
              "IsRequired", "ValidationJson", "TargetEntity", "IsActive",
              "CreatedAt", "UpdatedAt", "SafeHarborCategory", "RequiredByStudy"
            ) VALUES (
              {disease_id}, 'stage', 'Clinical Stage', 'string', false,
              1, 120, true, true,
              'eq', 'select', true, true,
              true, '{{"enum": ["I", "II", "III", "IV"]}}', 'Sample', true,
              now(), now(), 'categorical', true
            )""",
        env,
    )

    clean_row = {
        "subject_code": f"PAT-{suffix}",
        "sample_code": f"SMP-{suffix}",
        "collection_year": 2025,
        "age_at_collection": 90,
        "state_or_region": "CA",
        "sex": "F",
        "bmi": 24.1,
        "stage": "II",
    }

    offending_cases = [
        ("full_date", {**clean_row, "sample_code": f"SMP-D-{suffix}", "collection_year": "1982-04-19"}, "1982-04-19"),
        ("age_93", {**clean_row, "sample_code": f"SMP-A-{suffix}", "age_at_collection": 93}, "age_exceeds_90_cap"),
        ("sub_state_zip", {**clean_row, "sample_code": f"SMP-Z-{suffix}", "state_or_region": "94107"}, "94107"),
        ("sub_state_city", {**clean_row, "sample_code": f"SMP-C-{suffix}", "state_or_region": "San Francisco"}, "San Francisco"),
        ("name_like", {**clean_row, "sample_code": f"SMP-N-{suffix}", "stage": "Doe, Jane"}, "Doe, Jane"),
        ("free_text_col", {**clean_row, "sample_code": f"SMP-F-{suffix}", "notes": "free text"}, "free text"),
        ("missing_required", {k: v for k, v in clean_row.items() if k != "stage"}, "required_field_missing"),
    ]

    before_records = int(
        _psql(f"SELECT count(*) FROM omics_clinical.results_clinical_record WHERE disease_id = {disease_id}", env)
    )

    for label, bad_row, planted_token in offending_cases:
        # Mix 1 clean row + 1 offending row -> WHOLE batch must be refused!
        batch_json = json.dumps([clean_row, bad_row])
        raw = _psql(
            f"""SELECT omics_clinical.sp_results_intake_write(
                  {study_id}, {disease_id}, {_sql_lit(batch_json)}::jsonb, 'batch-{label}', 1
                )::text""",
            env,
        )
        res = json.loads(raw)
        assert res["accepted"] is False, f"Case {label} should have been refused: {res}"
        assert res["written_count"] == 0, f"Whole-batch refusal violated for {label}"
        assert res["refused_count"] == 2, f"Whole batch count expected 2 refused for {label}: {res}"
        assert len(res["reason_codes"]) >= 1, f"Case {label} missing reason_codes: {res}"

        # Ledger must record counts and reason codes ONLY — never raw offending values
        if planted_token not in ("age_exceeds_90_cap", "required_field_missing"):
            ledger_dump = _psql(
                f"""SELECT row_to_json(l)::text
                    FROM omics_clinical.results_intake_ledger l
                    WHERE l.id = {int(res['ledger_id'])}""",
                env,
            )
            assert planted_token not in ledger_dump, f"Ledger leaked value {planted_token!r}: {ledger_dump}"

    # Zero rows written to results_clinical_record across all refused batches
    after_refused = int(
        _psql(f"SELECT count(*) FROM omics_clinical.results_clinical_record WHERE disease_id = {disease_id}", env)
    )
    assert after_refused == before_records

    # Clean batch succeeds and writes to results_clinical_record
    clean_raw = _psql(
        f"""SELECT omics_clinical.sp_results_intake_write(
              {study_id}, {disease_id}, {_sql_lit(json.dumps([clean_row]))}::jsonb, 'batch-clean', 1
            )::text""",
        env,
    )
    clean_res = json.loads(clean_raw)
    assert clean_res["accepted"] is True, clean_res
    assert clean_res["written_count"] == 1
    assert (
        int(_psql(f"SELECT count(*) FROM omics_clinical.results_clinical_record WHERE disease_id = {disease_id}", env))
        == before_records + 1
    )

    # Direct write bypassing ResultsIntake.Validate is refused by trigger
    with pytest.raises(RuntimeError, match="results_intake_ledger|foreign key|validated|not present|accepted"):
        _psql(
            f"""INSERT INTO omics_clinical.results_clinical_record (
                  intake_ledger_id, study_id, disease_id, subject_code, sample_code, collection_year, age_at_collection
                ) VALUES (999999999, {study_id}, {disease_id}, 'PAT-BYPASS', 'SMP-BYPASS', 2025, 55)""",
            env,
        )

    # Gate ledger is read-only / append-only
    with pytest.raises(RuntimeError, match="append-only"):
        _psql("DELETE FROM omics_clinical.results_intake_ledger", env)
