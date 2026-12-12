"""HIPAA Phase C PostgreSQL tests for O14 (FileKind / Determination), O8 (IntakeBatch / GateRecord), O15 (CpgMatrixPolicy), and O9 (EgressPolicy)."""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from pathlib import Path
from shutil import which

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
LEGACY_SQL_DIR = REPO_ROOT / "workflow_engine" / "sql_pg"


def _safe_study_code() -> str:
    return f"ST{uuid.uuid4().hex[:4]}X{uuid.uuid4().hex[:3]}".upper()


def _fresh_study_id() -> int:
    return 820000 + (int(uuid.uuid4().hex[:4], 16) % 50000)


def _sql_lit(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


@pytest.fixture(scope="module")
def pg_phase_c_deid_env():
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


def test_pg_o14_file_kinds_and_determination_lifecycle(pg_phase_c_deid_env: dict[str, str]) -> None:
    env = pg_phase_c_deid_env
    # BAM is seeded non-exportable and CHECK constraint prevents making it exportable
    assert _psql("SELECT exportable FROM omics_clinical.file_kind WHERE code = 'bam'", env) == "f"
    with pytest.raises(RuntimeError, match="ck_file_kind_bam_never_exportable"):
        _psql("UPDATE omics_clinical.file_kind SET exportable = true WHERE code = 'bam'", env)

    # AuditReads is true on genomic Meta classes
    audited = _psql(
        """SELECT count(*) FROM "Meta"."Classes"
           WHERE "Name" IN (
             'omics/FileKind', 'omics/DeidentificationDetermination',
             'omics/ExportBatch', 'omics/IntakeBatch', 'omics/GateRecord', 'omics/CpgMatrixPolicy'
           ) AND "AuditReads" = true""",
        env,
    )
    assert audited == "6"

    study_id = _fresh_study_id()

    # Before determination: fastq refused, qc_json allowed
    res_before = json.loads(
        _psql(f"SELECT omics_clinical.fn_check_file_kind_export_allowed({study_id}, 'fastq')::text", env)
    )
    assert res_before["allowed"] is False
    assert res_before["reason_code"] == "determination_missing_or_expired"

    res_qc = json.loads(
        _psql(f"SELECT omics_clinical.fn_check_file_kind_export_allowed({study_id}, 'qc_json')::text", env)
    )
    assert res_qc["allowed"] is True

    # Unknown file kind and BAM refused
    assert (
        json.loads(_psql(f"SELECT omics_clinical.fn_check_file_kind_export_allowed({study_id}, 'vcf')::text", env))[
            "reason_code"
        ]
        == "file_kind_unknown"
    )
    assert (
        json.loads(_psql(f"SELECT omics_clinical.fn_check_file_kind_export_allowed({study_id}, 'bam')::text", env))[
            "reason_code"
        ]
        == "file_kind_not_exportable"
    )

    # Cannot record determination covering bam
    doc_sha = "b" * 64
    with pytest.raises(RuntimeError, match="file_kind_not_exportable|not exportable|non-exportable"):
        _psql(
            f"""SELECT omics_clinical.sp_deid_determination_record(
                  {study_id}, 'expert_determination', ARRAY['fastq','bam']::text[],
                  'invalid bam coverage', now() - interval '1 day', now() + interval '365 days',
                  '{doc_sha}', 'mask', 'GRCh38-synthetic-common-snps-v1', 1
                )""",
            env,
        )

    # Record active determination covering fastq, h5, matrix
    det_id = int(
        _psql(
            f"""SELECT omics_clinical.sp_deid_determination_record(
                  {study_id}, 'expert_determination', ARRAY['fastq','h5','matrix']::text[],
                  'synthetic test conditions', now() - interval '1 day', now() + interval '365 days',
                  '{doc_sha}', 'mask', 'GRCh38-synthetic-common-snps-v1', 1
                )""",
            env,
        )
    )
    res_after = json.loads(
        _psql(f"SELECT omics_clinical.fn_check_file_kind_export_allowed({study_id}, 'fastq')::text", env)
    )
    assert res_after["allowed"] is True
    assert res_after["determination_id"] == det_id

    # Revoke determination -> fastq refused again
    _psql(f"SELECT omics_clinical.sp_deid_determination_revoke({det_id})", env)
    res_revoked = json.loads(
        _psql(f"SELECT omics_clinical.fn_check_file_kind_export_allowed({study_id}, 'fastq')::text", env)
    )
    assert res_revoked["allowed"] is False


def test_pg_o8_intake_batch_admit_gate_record_and_o15_cpg_policy(pg_phase_c_deid_env: dict[str, str]) -> None:
    env = pg_phase_c_deid_env
    study_code = _safe_study_code()
    study_id = _fresh_study_id()
    inst_id = int(
        _psql(
            f"""INSERT INTO portal."Institutions" ("Name") VALUES ('O8-Inst-{study_code}') RETURNING "ID" """,
            env,
        )
    )
    obj_key = f"{study_code}/{uuid.uuid4()}.fastq.gz"
    sha = "c" * 64
    files_json = json.dumps(
        [{"object_key": obj_key, "file_kind": "fastq", "plaintext_sha256": sha, "parse_ok": True}]
    )

    # 1. Refused without active DUA (O12)
    r_no_dua = json.loads(
        _psql(
            f"SELECT omics_clinical.sp_intake_batch_admit({study_id}, {_sql_lit(study_code)}, {_sql_lit(files_json)}::jsonb, 1)::text",
            env,
        )
    )
    assert r_no_dua["admitted"] is False
    assert "dua" in r_no_dua["reason_code"]

    # Record active DUA (O12)
    _psql(
        f"""SELECT omics_clinical.sp_dua_create(
              {study_id}, {inst_id}, ARRAY['research_methylation']::text[],
              true, true, now() - interval '1 day', now() + interval '365 days',
              '{sha}', 1
            )""",
        env,
    )

    # 2. Refused without active determination (O14)
    r_no_det = json.loads(
        _psql(
            f"SELECT omics_clinical.sp_intake_batch_admit({study_id}, {_sql_lit(study_code)}, {_sql_lit(files_json)}::jsonb, 1)::text",
            env,
        )
    )
    assert r_no_det["admitted"] is False
    assert r_no_det["reason_code"] == "determination_missing_or_expired"

    # Record active determination (O14)
    det_id = int(
        _psql(
            f"""SELECT omics_clinical.sp_deid_determination_record(
                  {study_id}, 'expert_determination', ARRAY['fastq','h5','matrix']::text[],
                  'synthetic o8 test', now() - interval '1 day', now() + interval '365 days',
                  '{sha}', 'mask', 'GRCh38-synthetic-common-snps-v1', 1
                )""",
            env,
        )
    )

    # 3. Refused on unparseable file
    bad_parse = json.dumps(
        [{"object_key": obj_key, "file_kind": "fastq", "plaintext_sha256": sha, "parse_ok": False}]
    )
    r_bad_parse = json.loads(
        _psql(
            f"SELECT omics_clinical.sp_intake_batch_admit({study_id}, {_sql_lit(study_code)}, {_sql_lit(bad_parse)}::jsonb, 1)::text",
            env,
        )
    )
    assert r_bad_parse["admitted"] is False
    assert r_bad_parse["reason_code"] == "file_unparseable"
    assert _psql(f"SELECT omics_clinical.fn_object_has_admitted_gate_record({_sql_lit(obj_key)})", env) == "f"

    # 4. Admitted when active DUA + active determination + valid UUID key + SHA-256 + parse_ok
    r_ok = json.loads(
        _psql(
            f"SELECT omics_clinical.sp_intake_batch_admit({study_id}, {_sql_lit(study_code)}, {_sql_lit(files_json)}::jsonb, 1)::text",
            env,
        )
    )
    assert r_ok["admitted"] is True
    assert _psql(f"SELECT omics_clinical.fn_object_has_admitted_gate_record({_sql_lit(obj_key)})", env) == "t"

    # GateRecord is append-only
    with pytest.raises(RuntimeError, match="append-only"):
        _psql("DELETE FROM omics_clinical.gate_record", env)

    # O15: CpgMatrixPolicy.Apply
    matrix_key = f"{study_code}/{uuid.uuid4()}.matrix.h5"
    # Without policy -> refused
    r_cpg_none = json.loads(
        _psql(
            f"SELECT omics_clinical.sp_cpg_matrix_policy_apply({study_id}, 'GRCh38', {_sql_lit(matrix_key)}, 100, 4, 4, 0, '{sha}')::text",
            env,
        )
    )
    assert r_cpg_none["allowed"] is False

    # Study with allow_per_cpg_matrix = false -> refused
    _psql(
        f"""INSERT INTO omics_clinical.cpg_matrix_policy (
              study_id, determination_id, genome_build, allow_per_cpg_matrix,
              snp_action, reference_version, policy_version
            ) VALUES ({study_id}, {det_id}, 'GRCh38', false, 'mask', 'GRCh38-synthetic-common-snps-v1', 'cpg-v1')""",
        env,
    )
    r_cpg_disallowed = json.loads(
        _psql(
            f"SELECT omics_clinical.sp_cpg_matrix_policy_apply({study_id}, 'GRCh38', {_sql_lit(matrix_key)}, 100, 4, 4, 0, '{sha}')::text",
            env,
        )
    )
    assert r_cpg_disallowed["allowed"] is False
    assert r_cpg_disallowed["reason_code"] == "per_cpg_matrix_not_allowed_for_study"

    # Enable mask policy -> accepted and policy_version recorded
    _psql(
        f"""UPDATE omics_clinical.cpg_matrix_policy
            SET allow_per_cpg_matrix = true, snp_action = 'mask', policy_version = 'cpg-v2'
            WHERE study_id = {study_id} AND genome_build = 'GRCh38'""",
        env,
    )
    r_cpg_ok = json.loads(
        _psql(
            f"SELECT omics_clinical.sp_cpg_matrix_policy_apply({study_id}, 'GRCh38', {_sql_lit(matrix_key)}, 100, 4, 4, 0, '{sha}')::text",
            env,
        )
    )
    assert r_cpg_ok["allowed"] is True
    assert r_cpg_ok["policy_version"] == "cpg-v2"
    assert (
        _psql(
            f"SELECT policy_version FROM omics_clinical.cpg_matrix_record WHERE object_key = {_sql_lit(matrix_key)}",
            env,
        )
        == "cpg-v2"
    )


def test_pg_o9_egress_policy_check_and_content_free_ledger(pg_phase_c_deid_env: dict[str, str]) -> None:
    env = pg_phase_c_deid_env

    # Clean heartbeat allowed
    ok_res = json.loads(
        _psql(
            """SELECT omics_clinical.sp_egress_policy_check(
                 'heartbeat', '{"worker_id": 7, "extend_seconds": 300}'::jsonb
               )::text""",
            env,
        )
    )
    assert ok_res["allowed"] is True
    assert ok_res["decision"] == "allowed"
    assert ok_res["rule_hit"] is None

    # Planted SSN in fail_task blocked in enforce mode; ledger stores NO content
    bad_res = json.loads(
        _psql(
            """SELECT omics_clinical.sp_egress_policy_check(
                 'fail_task',
                 '{"worker_id": 7, "error_code": 500, "error_message": "Patient SSN 123-45-6789"}'::jsonb
               )::text""",
            env,
        )
    )
    assert bad_res["allowed"] is False
    assert bad_res["decision"] == "blocked"
    assert bad_res["rule_hit"] == "ssn"

    ledger_row = _psql(
        f"SELECT row_to_json(e)::text FROM omics_clinical.egress_ledger e WHERE e.id = {int(bad_res['ledger_id'])}",
        env,
    )
    assert "123-45-6789" not in ledger_row
    assert "ssn" in ledger_row

    # Absolute path in log_shipping blocked
    path_res = json.loads(
        _psql(
            """SELECT omics_clinical.sp_egress_policy_check(
                 'log_shipping',
                 '{"worker_id": 7, "component": "w", "level": "INFO", "event_code": "e", "code_path": "/home/clinic/raw.fastq"}'::jsonb
               )::text""",
            env,
        )
    )
    assert path_res["allowed"] is False
    assert path_res["rule_hit"] == "absolute_path"

    # report_only mode allows and logs would_block
    _psql(
        """INSERT INTO omics_clinical.egress_policy (
             policy_name, mode, allowed_message_kinds, allowed_fields_by_kind, is_active
           )
           SELECT 'test_report_only', 'report_only', allowed_message_kinds, allowed_fields_by_kind, true
           FROM omics_clinical.egress_policy
           WHERE policy_name = 'default_worker_egress'
           ON CONFLICT (policy_name) DO UPDATE SET
             mode = 'report_only',
             allowed_message_kinds = EXCLUDED.allowed_message_kinds,
             allowed_fields_by_kind = EXCLUDED.allowed_fields_by_kind,
             is_active = true""",
        env,
    )
    ro_res = json.loads(
        _psql(
            """SELECT omics_clinical.sp_egress_policy_check(
                 'fail_task',
                 '{"worker_id": 7, "error_code": 500, "error_message": "jane@clinic.example"}'::jsonb,
                 'test_report_only'
               )::text""",
            env,
        )
    )
    assert ro_res["allowed"] is True
    assert ro_res["decision"] == "reported_only"
    assert ro_res["rule_hit"] == "email"

    # Egress ledger is append-only
    with pytest.raises(RuntimeError, match="append-only"):
        _psql("DELETE FROM omics_clinical.egress_ledger", env)
