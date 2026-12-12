"""R4 PR3: Meta backfill and rollback API."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def pg_backfill_env():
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
    env.setdefault("PGDATABASE", os.environ.get("POSTGRES_DB", "goliath_omics_backfill_test"))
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


def test_backfill_and_rollback_disease(pg_backfill_env: dict[str, str]) -> None:
    env = pg_backfill_env
    pending_before = int(_psql("SELECT omics_clinical.fn_meta_backfill_count('disease')", env))
    suffix = f"{uuid.uuid4().hex[:4]}X{uuid.uuid4().hex[:3]}"
    disease_id = _psql(
        f"""
        INSERT INTO portal."Diseases" ("Name")
        VALUES ('backfill-{suffix}')
        RETURNING "ID"
        """,
        env,
    )
    before_sum = _psql("SELECT omics_clinical.fn_meta_legacy_checksum('disease')", env)
    assert int(_psql("SELECT omics_clinical.fn_meta_backfill_count('disease')", env)) == pending_before + 1
    mirrored = _psql("SELECT omics_clinical.sp_meta_backfill_entity('disease')", env)
    assert int(mirrored) >= 1
    assert _psql("SELECT omics_clinical.fn_meta_backfill_count('disease')", env) == "0"
    after_sum = _psql("SELECT omics_clinical.fn_meta_legacy_checksum('disease')", env)
    assert before_sum == after_sum
    meta_id = _psql(f'SELECT "MetaObjectID" FROM portal."Diseases" WHERE "ID" = {disease_id}', env)
    assert meta_id.isdigit()
    cleared = _psql("SELECT omics_clinical.sp_meta_rollback_entity('disease')", env)
    assert int(cleared) >= 1
    assert _psql(f'SELECT "MetaObjectID" FROM portal."Diseases" WHERE "ID" = {disease_id}', env) == ""


def test_backfill_institution_patient_sample_sets_parent_label(pg_backfill_env: dict[str, str]) -> None:
    """Parent platform classes require Label (Organization, Person, Material)."""
    env = pg_backfill_env
    suffix = f"{uuid.uuid4().hex[:4]}X{uuid.uuid4().hex[:3]}"
    institution_id = _psql(
        f"""
        INSERT INTO portal."Institutions" ("Name")
        VALUES ('ENA-{suffix}')
        RETURNING "ID"
        """,
        env,
    )
    patient_id = _psql(
        f"""
        INSERT INTO portal."Patients" ("Name", "InstitutionID", "ExternalID")
        VALUES ('HGTEST-{suffix}', {institution_id}, 'HGTEST-{suffix}')
        RETURNING "ID"
        """,
        env,
    )
    sample_id = _psql(
        f"""
        INSERT INTO portal."Samples" ("SampleName", "PatientID")
        VALUES ('sample-{suffix}', {patient_id})
        RETURNING "ID"
        """,
        env,
    )
    for entity in ("institution", "patient", "sample"):
        before = _psql(f"SELECT omics_clinical.fn_meta_legacy_checksum('{entity}')", env)
        mirrored = _psql(f"SELECT omics_clinical.sp_meta_backfill_entity('{entity}')", env)
        assert int(mirrored) >= 1
        assert _psql(f"SELECT omics_clinical.fn_meta_backfill_count('{entity}')", env) == "0"
        assert _psql(f"SELECT omics_clinical.fn_meta_legacy_checksum('{entity}')", env) == before
    inst_meta = _psql(f'SELECT "MetaObjectID" FROM portal."Institutions" WHERE "ID" = {institution_id}', env)
    pat_meta = _psql(f'SELECT "MetaObjectID" FROM portal."Patients" WHERE "ID" = {patient_id}', env)
    samp_meta = _psql(f'SELECT "MetaObjectID" FROM portal."Samples" WHERE "ID" = {sample_id}', env)
    assert inst_meta.isdigit() and pat_meta.isdigit() and samp_meta.isdigit()
    inst_label = _psql(f'SELECT "Label" FROM "Meta"."VOmicsInstitution" WHERE "ID" = {inst_meta}', env)
    pat_label = _psql(f'SELECT "Label" FROM "Meta"."VOmicsPatient" WHERE "ID" = {pat_meta}', env)
    samp_label = _psql(f'SELECT "Label" FROM "Meta"."VOmicsSample" WHERE "ID" = {samp_meta}', env)
    assert inst_label == f"ENA-{suffix}"
    assert pat_label == f"HGTEST-{suffix}"
    assert samp_label == f"sample-{suffix}"


def test_o11_patient_mirror_omits_year_born_and_authorized_purge_preserves_ledger_chain(
    pg_backfill_env: dict[str, str],
) -> None:
    """HIPAA O11: Meta patient mirror omits YearBorn, history scrubs tier-1 columns, and authorized purge leaves fn_ledger_verify_all() at 0 rows."""
    env = pg_backfill_env
    suffix = f"{uuid.uuid4().hex[:4]}X{uuid.uuid4().hex[:3]}".upper()
    institution_id = _psql(
        f"""INSERT INTO portal."Institutions" ("Name") VALUES ('O11-{suffix}') RETURNING "ID" """,
        env,
    )
    patient_id = _psql(
        f"""INSERT INTO portal."Patients" ("Name", "InstitutionID", "ExternalID", "YearBorn")
            VALUES ('PAT-{suffix}', {institution_id}, 'EXT-{suffix}', 1978)
            RETURNING "ID" """,
        env,
    )
    sample_id = _psql(
        f"""INSERT INTO portal."Samples" ("SampleName", "PatientID", "Height", "Weight", "BMI", "Age")
            VALUES ('SMP-{suffix}', {patient_id}, 175, 72, 23.5, 47)
            RETURNING "ID" """,
        env,
    )

    # 1. New record_history entries must NOT contain O10 tier-1-only columns (YearBorn, Height, Weight).
    pat_hist = _psql(
        f"""SELECT after_doc::text FROM omics_clinical.record_history
            WHERE table_name = 'portal.Patients' AND row_key = jsonb_build_object('ID', {patient_id})
            ORDER BY history_id DESC LIMIT 1""",
        env,
    )
    assert "YearBorn" not in pat_hist
    samp_hist = _psql(
        f"""SELECT after_doc::text FROM omics_clinical.record_history
            WHERE table_name = 'portal.Samples' AND row_key = jsonb_build_object('ID', {sample_id})
            ORDER BY history_id DESC LIMIT 1""",
        env,
    )
    assert "Height" not in samp_hist
    assert "Weight" not in samp_hist
    assert "BMI" in samp_hist

    # 2. Meta backfill mirror must leave YearBorn NULL in Meta Tier 2.
    _psql(f"SELECT omics_clinical.sp_meta_mirror_patient({patient_id})", env)
    pat_meta = _psql(f'SELECT "MetaObjectID" FROM portal."Patients" WHERE "ID" = {patient_id}', env)
    year_born_meta = _psql(
        f'SELECT COALESCE("year_born"::text, \'\') FROM "Meta"."VOmicsPatient" WHERE "ID" = {pat_meta}',
        env,
    )
    assert year_born_meta == ""

    # 3. Plant a simulated legacy test history row containing tier-1 YearBorn, then run authorized purge with tombstones.
    planted_id = int(
        _psql(
            f"""INSERT INTO omics_clinical.record_history (table_name, row_key, op, after_doc)
                VALUES (
                  'portal.Patients',
                  jsonb_build_object('ID', {patient_id}),
                  'insert',
                  jsonb_build_object('ID', {patient_id}, 'Name', 'PAT-{suffix}', 'YearBorn', 1978)
                )
                RETURNING history_id""",
            env,
        )
    )
    assert int(_psql("SELECT count(*) FROM omics_clinical.fn_record_history_find_tier1_rows()", env)) >= 1

    purge_out = _psql(
        "SELECT purged_count || ':' || ledger_verified FROM omics_clinical.sp_record_history_purge_tier1('o11_test_history_cleanup', 1)",
        env,
    )
    purged_n, verified = purge_out.split(":")
    assert int(purged_n) >= 1
    assert verified in ("t", "true")
    assert _psql(f"SELECT count(*) FROM omics_clinical.record_history WHERE history_id = {planted_id}", env) == "0"
    assert _psql("SELECT count(*) FROM omics_clinical.fn_record_history_find_tier1_rows()", env) == "0"

    # 4. GoliathApp ledger verification must still return 0 broken rows after authorized purge with tombstones!
    if _psql("SELECT to_regprocedure('portal.fn_ledger_verify_all()') IS NOT NULL", env) == "t":
        assert _psql("SELECT count(*) FROM portal.fn_ledger_verify_all()", env) == "0"


