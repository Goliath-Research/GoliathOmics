"""HIPAA Phase F tests:
  - O11 G1: restricted Meta fields (omics/Patient.external_id, omics/Patient.year_born)
            storing AES-256-GCM ciphertext only in "Meta"."ObjValues" and "Meta"."ObjValuesHistory"
  - O19:    Subject erasure and right-to-delete workflow (omics/ErasureRequest Open -> Execute -> Verify,
            legal-hold blocking, locked-object deferral, electronic signature & ledger preservation,
            immutable / non-deletable erasure request trigger)
  - O20:    Restore drill procedure & verification (clean scratch DB, official apply/seed order,
            portal.sp_replay_shred_ledger(), portal.fn_ledger_verify_all() == 0,
            and portal.sp_session_restore_drill_record)
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from shutil import which
from typing import Any

import pytest

from goliath_omics.seed.meta_classes import CLINICAL_FIELD_SENSITIVITY

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = REPO_ROOT / "database" / "schema"


def _load_restore_drill_module() -> Any:
    path = REPO_ROOT / "scripts" / "omics_restore_drill_verify.py"
    spec = importlib.util.spec_from_file_location("omics_restore_drill_verify", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _safe_tag() -> str:
    """Letter-rich unique tag that can never form a 6-digit O22 MRN run."""
    parts = [uuid.uuid4().hex[:3], uuid.uuid4().hex[:3]]
    return f"F{parts[0]}X{parts[1]}".upper()


def _sql_lit(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


# ---------------------------------------------------------------------------
# Pure-Python unit tests (O11, O19 SQL guardrails, O20 scratch-DB safety)
# ---------------------------------------------------------------------------
def test_o11_restricted_meta_field_classification() -> None:
    assert CLINICAL_FIELD_SENSITIVITY[("omics/Patient", "external_id")] == "restricted"
    assert CLINICAL_FIELD_SENSITIVITY[("omics/Patient", "year_born")] == "restricted"
    assert CLINICAL_FIELD_SENSITIVITY[("omics/Patient", "name")] == "sensitive"
    assert CLINICAL_FIELD_SENSITIVITY[("omics/Sample", "sample_name")] == "sensitive"


def test_o19_schema_sql_guardrails() -> None:
    sql_text = (SCHEMA_DIR / "33_omics_erasure_and_restricted_fields.sql").read_text(encoding="utf-8")
    assert "'sql_function'" not in sql_text
    assert "omics/ErasureRequest" in sql_text
    assert "trg_erasure_request_no_delete" in sql_text
    assert "trg_meta_objs_erasure_request_no_delete" in sql_text
    assert "sp_erasure_request_open" in sql_text
    assert "sp_erasure_request_execute" in sql_text
    assert "sp_erasure_request_verify" in sql_text


def test_o20_restore_drill_refuses_protected_databases_and_supports_dry_run() -> None:
    mod = _load_restore_drill_module()
    for forbidden in ("GoliathOmics", "goliathomics", "goliath_omics", "goliath_prod", "production", "main", "postgres"):
        with pytest.raises(ValueError, match="restore_drill_refused_protected_database"):
            mod.validate_scratch_database_name(forbidden)

    with pytest.raises(ValueError, match="restore_drill_requires_scratch_db_name"):
        mod.validate_scratch_database_name("clinical_live_db")

    assert mod.validate_scratch_database_name("omics_restore_drill_scratch") == "omics_restore_drill_scratch"
    assert mod.validate_scratch_database_name("neon_backup_branch_20261212") == "neon_backup_branch_20261212"

    report = mod.run_omics_restore_drill(
        env={"PGDATABASE": "omics_restore_drill_scratch"},
        dry_run=True,
    )
    assert report.passed is True
    assert report.ledger_problems == 0
    assert report.database_name == "omics_restore_drill_scratch"


# ---------------------------------------------------------------------------
# PostgreSQL integration tests (O11 G1 + O19 + O20)
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def pg_phase_f_env() -> dict[str, str]:
    if not which("psql"):
        pytest.skip("psql not installed")
    app_sql = Path(
        os.environ.get(
            "GOLIATH_APP_SQL_DIR",
            str(REPO_ROOT / "_goliathapp" / "workflow_engine" / "sql_pg"),
        )
    )
    omics_apply = REPO_ROOT / "workflow_engine" / "sql_pg" / "apply_schema.sh"
    if not (app_sql / "apply_schema.sh").is_file() or not omics_apply.is_file():
        pytest.skip("schema apply scripts missing")

    env = os.environ.copy()
    env.setdefault("PGHOST", os.environ.get("POSTGRES_HOST", "localhost"))
    env.setdefault("PGPORT", os.environ.get("POSTGRES_PORT", "5432"))
    env.setdefault("PGUSER", os.environ.get("POSTGRES_USER", "postgres"))
    env.setdefault("PGDATABASE", os.environ.get("POSTGRES_DB", "goliath_omics_ci"))
    if env.get("POSTGRES_PASSWORD"):
        env["PGPASSWORD"] = env["POSTGRES_PASSWORD"]
    env.setdefault("PGPASSWORD", os.environ.get("PGPASSWORD", "methyl"))

    probe = subprocess.run(
        ["psql", "-q", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", "SELECT 1"],
        env=env,
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        pytest.skip("PostgreSQL not reachable")

    subprocess.run(["bash", str(app_sql / "apply_schema.sh")], env=env, check=True, cwd=str(app_sql))
    subprocess.run(["bash", str(omics_apply)], env=env, check=True, cwd=str(omics_apply.parent))
    seed_env = {**env, "PYTHONPATH": str(REPO_ROOT / "src")}
    subprocess.run(
        [sys.executable, "-m", "goliath_omics.seed.meta_classes"],
        env=seed_env,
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


def _create_scope(env: dict[str, str], tag: str) -> int:
    org_row = _psql(f"SELECT * FROM portal.sp_organization_create({_sql_lit('Org-' + tag)})", env)
    _org_id, scope_id_str = org_row.split("|")
    return int(scope_id_str)


def _create_admin_session(env: dict[str, str], *, tag: str, scope_id: int) -> tuple[int, str]:
    email = f"sec-{tag.lower()}@goliath.example"
    uid = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Users" (email, "FullName", "Active")
            VALUES ({_sql_lit(email)}, {_sql_lit('SecAdmin ' + tag)}, 1)
            RETURNING "ID"
            """,
            env,
        )
    )
    role_id = int(
        _psql(
            """SELECT "ID" FROM "RBAC"."Roles" WHERE "Name" = 'god_architect' LIMIT 1""",
            env,
        )
    )
    _psql(
        f"""
        INSERT INTO "RBAC"."Role_Permissions" ("RoleID", "PermissionID")
        SELECT {role_id}, p."ID"
        FROM "RBAC"."Permissions" p
        WHERE p."Name" IN (
          'platform.security.admin',
          'meta.object.write',
          'meta.object.read',
          'meta.schema.read',
          'meta.restricted.read'
        )
        ON CONFLICT DO NOTHING
        """,
        env,
    )
    _psql(
        f"""
        INSERT INTO "RBAC"."UserRoleGrants" ("UserID", "RoleID", "GrantType", "ScopeID", "Active", "GrantedAtUtc")
        VALUES ({uid}, {role_id}, 'DIRECT', {scope_id}, true, now())
        """,
        env,
    )
    _psql("SELECT portal.sp_security_meta_refresh_cache()", env)
    _psql(
        f"""
        INSERT INTO portal.security_grant_cache (
          grant_obj_id, user_id, role_id, scope_id, active, revoked_at_utc, bypass_scope
        )
        VALUES (-{uid}, {uid}, {role_id}, {scope_id}, true, NULL, true)
        ON CONFLICT DO NOTHING
        """,
        env,
    )
    tok = f"sec-tok-{tag}"
    sess_id = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Sessions" (
              "UserID", "Created", "ActiveScopeID", "AuthenticatedAtUtc", "MfaVerified"
            )
            VALUES ({uid}, now(), {scope_id}, now(), true)
            RETURNING "ID"
            """,
            env,
        )
    )
    _psql(
        f"""
        INSERT INTO "RBAC"."Session_Roles" ("SessionID", "RoleID")
        VALUES ({sess_id}, {role_id})
        """,
        env,
    )
    _psql(
        f"""
        INSERT INTO "RBAC"."SessionTokens" (
          "SessionID", "TokenHash", "ExpiresAtUtc", "LastRefreshedAtUtc"
        )
        VALUES ({sess_id}, wf.wf_sha256_text({_sql_lit(tok)}), now() + interval '8 hours', now())
        """,
        env,
    )
    _psql(
        f"""
        SELECT * FROM portal.sp_session_record_step_up(
          {_sql_lit(tok)}, ARRAY['mfa'], 'urn:mfa', now()
        )
        """,
        env,
    )
    return uid, tok


def _seed_storage_location(env: dict[str, str], tag: str) -> int:
    vendor_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_vendor_upsert(
              {_sql_lit('vendor-' + tag.lower())},
              {_sql_lit('Vendor ' + tag)},
              'signed',
              now(),
              {_sql_lit('a' * 64)},
              'Phase F test vendor'
            )
            """,
            env,
        )
    )
    return int(
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_location_upsert(
              {_sql_lit('loc-' + tag.lower())},
              {_sql_lit('Location ' + tag)},
              {vendor_id},
              's3_compatible',
              2::smallint,
              'https://s3.us-west-004.backblazeb2.com',
              {_sql_lit('bucket-' + tag.lower())},
              'us-west-004',
              NULL::bigint,
              NULL::text,
              {_sql_lit('ep-' + tag.lower())},
              true, true, true,
              now(),
              'ACTIVE'
            )
            """,
            env,
        )
    )


def _seed_validated_results_row(
    env: dict[str, str],
    *,
    tag: str,
    subject_code: str,
    study_id: int,
) -> int:
    disease_id = int(
        _psql(
            f"""INSERT INTO portal."Diseases" ("Name") VALUES ({_sql_lit('DIS-' + tag)}) RETURNING "ID" """,
            env,
        )
    )
    sample_code = f"SMP-{tag}"
    rows_json = json.dumps(
        [
            {
                "subject_code": subject_code,
                "sample_code": sample_code,
                "age_at_collection": 52,
                "collection_year": 2025,
                "sex": "F",
                "bmi": 24.1,
            }
        ]
    )
    _psql(
        f"""
        SELECT omics_clinical.sp_results_intake_write(
          {study_id}, {disease_id}, {_sql_lit(rows_json)}::jsonb, {_sql_lit('batch-' + tag)}, 1
        )
        """,
        env,
    )
    return int(
        _psql(
            f"SELECT count(*) FROM omics_clinical.results_clinical_record WHERE subject_code = {_sql_lit(subject_code)}",
            env,
        )
    )


def _import_goliathapp_security():
    """Import goliath_app.security modules from the installed gateway or GOLIATH_APP_SQL_DIR checkout."""
    try:
        from goliath_app.security import envelope, key_providers, meta_fields  # type: ignore[import-not-found]
        return envelope, key_providers, meta_fields
    except ImportError:
        app_sql = Path(
            os.environ.get(
                "GOLIATH_APP_SQL_DIR",
                str(REPO_ROOT / "_goliathapp" / "workflow_engine" / "sql_pg"),
            )
        )
        app_root = app_sql.parents[1]
        if (app_root / "goliath_app").is_dir() and str(app_root) not in sys.path:
            sys.path.insert(0, str(app_root))
        from goliath_app.security import envelope, key_providers, meta_fields  # type: ignore[import-not-found]
        return envelope, key_providers, meta_fields


def _make_local_key_provider(kp_mod: Any, key_file: Path) -> Any:
    key_file.write_text(
        json.dumps(
            {
                "active_version": "v1",
                "keys": {"v1": base64.b64encode(os.urandom(32)).decode("ascii")},
            }
        ),
        encoding="utf-8",
    )
    return kp_mod.LocalKeyProvider(key_file)


def test_pg_o11_restricted_meta_fields_store_ciphertext_only_in_objvalues_history(
    pg_phase_f_env: dict[str, str],
    tmp_path: Path,
) -> None:
    """HIPAA O11 (G1): omics/Patient.external_id and year_born are 'restricted', reject plaintext,
    and store AES-256-GCM ciphertext envelopes only in both Meta.ObjValues and Meta.ObjValuesHistory.
    """
    import psycopg

    env = pg_phase_f_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    _uid, tok = _create_admin_session(env, tag=tag, scope_id=scope_id)

    # 1. Confirm Sensitivity = 'restricted' on omics/Patient.external_id and year_born.
    restricted_cols = _psql(
        """
        SELECT string_agg(f."Name", ',' ORDER BY f."Name")
        FROM "Meta"."Fields" f
        JOIN "Meta"."Classes" c ON c."ID" = f."ClassID"
        WHERE c."Name" = 'omics/Patient' AND f."Sensitivity" = 'restricted'
        """,
        env,
    )
    assert restricted_cols == "external_id,year_born"

    # 2. Direct plaintext write to a restricted field MUST be rejected by GoliathApp G1 trigger.
    inst_id = int(
        _psql(
            f"""INSERT INTO portal."Institutions" ("Name") VALUES ({_sql_lit('INST-' + tag)}) RETURNING "ID" """,
            env,
        )
    )
    cls_id = int(_psql("""SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = 'omics/Patient' """, env))
    with pytest.raises(RuntimeError, match="AES-256-GCM ciphertext envelope"):
        _psql(
            f"""
            SELECT "Meta".sp_obj_insert(
              {cls_id},
              jsonb_build_object(
                'Label', {_sql_lit('TST-' + tag)},
                'institution_id', {inst_id},
                'name', {_sql_lit('TST-' + tag)},
                'external_id', 'PLAINTEXT-EXT-ID'
              )
            )
            """,
            env,
        )

    # 3. Encrypted write via GoliathApp G1 meta_obj_insert_encrypted stores ciphertext ONLY
    #    in both "Meta"."ObjValues" and "Meta"."ObjValuesHistory".
    envelope_mod, kp_mod, mf_mod = _import_goliathapp_security()
    provider = _make_local_key_provider(kp_mod, tmp_path / "local-kek.json")
    subject_code = f"TST-{tag}"
    secret_ext_id = f"EXT-SECRET-{tag}"
    secret_year_born = 1979

    conn = psycopg.connect(
        host=env["PGHOST"],
        port=env["PGPORT"],
        dbname=env["PGDATABASE"],
        user=env["PGUSER"],
        password=env["PGPASSWORD"],
    )
    try:
        obj_id = mf_mod.meta_obj_insert_encrypted(
            conn,
            tok,
            "omics/Patient",
            {
                "Label": subject_code,
                "institution_id": inst_id,
                "name": subject_code,
                "external_id": secret_ext_id,
                "year_born": secret_year_born,
            },
            key_provider=provider,
            subject_ref=subject_code,
        )
        conn.commit()

        # Verify raw DB rows in "Meta"."ObjValues" and "Meta"."ObjValuesHistory" contain ciphertext only.
        raw_obj_val = _psql(
            f"""SELECT "Data"::text FROM "Meta"."ObjValues" WHERE "ObjID" = {obj_id} AND "ClassID" = {cls_id}""",
            env,
        )
        assert secret_ext_id not in raw_obj_val
        assert str(secret_year_born) not in raw_obj_val
        parsed_obj = json.loads(raw_obj_val)
        assert envelope_mod.is_encrypted_envelope(parsed_obj["external_id"])
        assert envelope_mod.is_encrypted_envelope(parsed_obj["year_born"])

        raw_hist_rows = _psql(
            f"""
            SELECT COALESCE(string_agg("DataAfter"::text, E'\\n'), '')
            FROM "Meta"."ObjValuesHistory"
            WHERE "ObjID" = {obj_id} AND "DataAfter" IS NOT NULL
            """,
            env,
        )
        assert raw_hist_rows != ""
        assert secret_ext_id not in raw_hist_rows
        assert str(secret_year_born) not in raw_hist_rows
        assert '"$goliath_enc": "v1"' in raw_hist_rows or '"$goliath_enc":"v1"' in raw_hist_rows

        # Authorized read decrypts both fields back to plaintext.
        decrypted = mf_mod.meta_obj_get_decrypted(conn, tok, obj_id, key_provider=provider)
        assert decrypted["document"]["external_id"] == secret_ext_id
        assert decrypted["document"]["year_born"] == secret_year_born

        # Shredding the subject's data key makes reads return SHREDDED_PLACEHOLDER.
        _psql(
            f"SELECT * FROM portal.sp_session_shred_subject({_sql_lit(tok)}, {_sql_lit(subject_code)}, NULL, 'o11_test')",
            env,
        )
        after_shred = mf_mod.meta_obj_get_decrypted(conn, tok, obj_id, key_provider=provider)
        assert after_shred["document"]["external_id"] == envelope_mod.SHREDDED_PLACEHOLDER
        assert after_shred["document"]["year_born"] == envelope_mod.SHREDDED_PLACEHOLDER
    finally:
        conn.close()


def test_pg_o19_erasure_open_execute_verify_deferred_lock_signatures_and_no_delete(
    pg_phase_f_env: dict[str, str],
) -> None:
    """HIPAA O19: Open -> Execute -> Verify, locked-object deferral, electronic signature & ledger
    preservation (fn_ledger_verify_all() == 0), and immutable/non-deletable erasure request.
    """
    env = pg_phase_f_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    uid, tok = _create_admin_session(env, tag=tag, scope_id=scope_id)
    loc_id = _seed_storage_location(env, tag)

    subject_code = f"TST-{tag}"
    study_id = 9101

    # Seed clinical Patient + Sample (creates record_history rows) and mirror to Meta.
    inst_id = int(
        _psql(
            f"""INSERT INTO portal."Institutions" ("Name") VALUES ({_sql_lit('INST-' + tag)}) RETURNING "ID" """,
            env,
        )
    )
    pat_id = int(
        _psql(
            f"""INSERT INTO portal."Patients" ("Name", "InstitutionID", "Sex")
                VALUES ({_sql_lit(subject_code)}, {inst_id}, 'F')
                RETURNING "ID" """,
            env,
        )
    )
    _psql(
        f"""INSERT INTO portal."Samples" ("SampleName", "PatientID", "Age")
            VALUES ({_sql_lit('SMP-' + tag)}, {pat_id}, 45)""",
        env,
    )
    pat_meta_id = int(_psql(f"SELECT omics_clinical.sp_meta_mirror_patient({pat_id})", env))
    _psql(
        f"""INSERT INTO portal."ScopedMetaObjects" ("ObjID", "ScopeID")
            VALUES ({pat_meta_id}, {scope_id}) ON CONFLICT DO NOTHING""",
        env,
    )

    # Create a platform/ElectronicSignature on the patient's Meta object (must be preserved by Execute).
    sig_meaning_cls = int(
        _psql("""SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = 'platform/SignatureMeaning' """, env)
    )
    meaning_obj_id = int(
        _psql(
            f"""
            SELECT "Meta".sp_obj_insert(
              {sig_meaning_cls},
              jsonb_build_object(
                'Label', {_sql_lit('Clinical Review ' + tag)},
                'Meaning', {_sql_lit('clinical_review_' + tag.lower())},
                'Description', 'Clinical QA approval'
              )
            )
            """,
            env,
        )
    )
    _psql(
        f"""INSERT INTO portal."ScopedMetaObjects" ("ObjID", "ScopeID")
            VALUES ({meaning_obj_id}, {scope_id}) ON CONFLICT DO NOTHING""",
        env,
    )
    sig_cls = int(_psql("SELECT portal.fn_signature_class_id()", env))
    sig_obj_id = int(
        _psql(
            f"""
            SELECT "Meta".sp_obj_insert(
              {sig_cls},
              jsonb_build_object(
                'Label', {_sql_lit('Sig ' + tag)},
                'TargetKind', 'meta.object',
                'TargetKey', {_sql_lit(str(pat_meta_id))},
                'Meaning', {_sql_lit('clinical_review_' + tag.lower())},
                'MeaningLabel', {_sql_lit('Clinical Review ' + tag)},
                'MeaningObjID', {meaning_obj_id},
                'SignerUserID', {uid},
                'SignerFullName', {_sql_lit('SecAdmin ' + tag)},
                'SignerEmail', {_sql_lit('sec-' + tag.lower() + '@goliath.example')},
                'SignedAtUtc', to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                'ContentSha256', {_sql_lit('b' * 64)},
                'SessionID', 1
              )
            )
            """,
            env,
        )
    )
    assert sig_obj_id > 0

    # Seed validated results row.
    assert _seed_validated_results_row(env, tag=tag, subject_code=subject_code, study_id=study_id) == 1

    # Seed per-subject S4 data key + 1 unlocked StoredObject + 1 object-locked StoredObject.
    dk_id = str(uuid.uuid4())
    wrapped_b64 = base64.b64encode(b"wrapped-dek-o19").decode("ascii")
    _psql(
        f"""
        SELECT * FROM portal.sp_session_data_key_register(
          {_sql_lit(tok)}, {_sql_lit(dk_id)}, {_sql_lit(subject_code)},
          'storage_object', 'local', 'local-test', 'v1', {_sql_lit(wrapped_b64)}
        )
        """,
        env,
    )
    unlocked_obj_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {loc_id}, {_sql_lit(f'STUDY01/{uuid.uuid4()}.fastq.gz')}, {_sql_lit(subject_code)},
              'fastq', {_sql_lit('c' * 64)}, 1024::bigint, {_sql_lit('d' * 64)}, {_sql_lit(dk_id)}::uuid,
              NULL::timestamptz, 'NONE', {uid}
            )
            """,
            env,
        )
    )
    locked_obj_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {loc_id}, {_sql_lit(f'STUDY01/{uuid.uuid4()}.h5')}, {_sql_lit(subject_code)},
              'h5', {_sql_lit('e' * 64)}, 2048::bigint, {_sql_lit('f' * 64)}, {_sql_lit(dk_id)}::uuid,
              now() + interval '30 days', 'COMPLIANCE', {uid}
            )
            """,
            env,
        )
    )

    # 1. Open erasure request.
    req_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_erasure_request_open(
              {_sql_lit(subject_code)}, 'subject_request', {study_id}, NULL, {uid}, 'Phase F O19 test'
            )
            """,
            env,
        )
    )
    assert req_id > 0

    meta_obj_id = int(
        _psql(f"SELECT meta_obj_id FROM omics_clinical.erasure_request WHERE id = {req_id}", env)
    )
    assert meta_obj_id > 0

    # 2. Prove DELETE is blocked on both omics_clinical.erasure_request and "Meta"."Objs".
    with pytest.raises(RuntimeError, match="erasure_request_delete_forbidden"):
        _psql(f"DELETE FROM omics_clinical.erasure_request WHERE id = {req_id}", env)
    with pytest.raises(RuntimeError, match="erasure_request_meta_delete_forbidden"):
        _psql(f"""DELETE FROM "Meta"."Objs" WHERE "ID" = {meta_obj_id}""", env)

    # 3. Execute erasure.
    exec_out = _psql(
        f"""
        SELECT status, deleted_results_rows, purged_history_rows, deleted_objects,
               deferred_locked_objects, shredded_subject_keys, preserved_signature_count,
               executed_at_utc IS NOT NULL
        FROM omics_clinical.sp_erasure_request_execute({_sql_lit(tok)}, {req_id})
        """,
        env,
    )
    (
        status,
        del_res,
        purged_hist,
        del_objs,
        def_objs,
        shred_keys,
        pres_sigs,
        has_exec_ts,
    ) = exec_out.split("|")
    assert status == "executed"
    assert int(del_res) == 1
    assert int(purged_hist) >= 2
    assert int(del_objs) == 1
    assert int(def_objs) == 1
    assert int(shred_keys) == 1
    assert int(pres_sigs) == 1
    assert has_exec_ts == "t"

    # Confirm unlocked object is DELETED and locked object is deferred in stored_object_deferred_deletion.
    assert _psql(f"SELECT status FROM omics_clinical.stored_object WHERE id = {unlocked_obj_id}", env) == "DELETED"
    assert (
        _psql(
            f"SELECT status FROM omics_clinical.stored_object_deferred_deletion WHERE stored_object_id = {locked_obj_id}",
            env,
        )
        == "PENDING_LOCK_EXPIRY"
    )

    # Confirm electronic signature was preserved untouched.
    assert (
        _psql(
            f"""SELECT count(*) FROM "Meta"."ObjValues" WHERE "ObjID" = {sig_obj_id} AND "ClassID" = {sig_cls}""",
            env,
        )
        == "1"
    )

    # Confirm all ledgers verify cleanly (0 failures).
    assert _psql("SELECT count(*) FROM portal.fn_ledger_verify_all()", env) == "0"

    # 4. Verify erasure.
    verify_out = _psql(
        f"""
        SELECT status, remaining_results_rows, remaining_unlocked_objects, remaining_active_keys,
               shred_ledger_entries, subject_read_state, ledger_verify_failure_count,
               verified_at_utc IS NOT NULL
        FROM omics_clinical.sp_erasure_request_verify({_sql_lit(tok)}, {req_id})
        """,
        env,
    )
    (
        v_status,
        rem_res,
        rem_objs,
        rem_keys,
        shred_entries,
        read_state,
        ledger_fails,
        has_ver_ts,
    ) = verify_out.split("|")
    assert v_status == "verified"
    assert int(rem_res) == 0
    assert int(rem_objs) == 0
    assert int(rem_keys) == 0
    assert int(shred_entries) >= 1
    assert read_state == "shredded"
    assert int(ledger_fails) == 0
    assert has_ver_ts == "t"

    # Clean up test's deferred-deletion row so subsequent S10 purge tests on the shared CI DB stay isolated.
    _psql(
        f"DELETE FROM omics_clinical.stored_object_deferred_deletion WHERE stored_object_id = {locked_obj_id}",
        env,
    )


def test_pg_o19_legal_hold_blocks_erasure_until_released(pg_phase_f_env: dict[str, str]) -> None:
    """HIPAA O19: S10 storage_retention_policy.legal_hold and omics_clinical.subject_legal_hold
    both block Execute with status='blocked_legal_hold' without deleting results, objects, or keys.
    """
    env = pg_phase_f_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    uid, tok = _create_admin_session(env, tag=tag, scope_id=scope_id)
    loc_id = _seed_storage_location(env, tag)

    subject_code = f"TST-{tag}"
    study_id = 9202
    assert _seed_validated_results_row(env, tag=tag, subject_code=subject_code, study_id=study_id) == 1

    dk_id = str(uuid.uuid4())
    wrapped_b64 = base64.b64encode(b"wrapped-dek-hold").decode("ascii")
    _psql(
        f"""
        SELECT * FROM portal.sp_session_data_key_register(
          {_sql_lit(tok)}, {_sql_lit(dk_id)}, {_sql_lit(subject_code)},
          'storage_object', 'local', 'local-test', 'v1', {_sql_lit(wrapped_b64)}
        )
        """,
        env,
    )
    obj_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {loc_id}, {_sql_lit(f'STUDY02/{uuid.uuid4()}.fastq.gz')}, {_sql_lit(subject_code)},
              'fastq', {_sql_lit('1' * 64)}, 512::bigint, {_sql_lit('2' * 64)}, {_sql_lit(dk_id)}::uuid,
              NULL::timestamptz, 'NONE', {uid}
            )
            """,
            env,
        )
    )

    # 1. Place S10 StorageRetentionPolicy legal_hold = true.
    pol_code = f"pol-hold-{tag.lower()}"
    _psql(
        f"""
        SELECT omics_clinical.sp_storage_retention_policy_upsert(
          {_sql_lit(pol_code)}, 'fastq', {loc_id}, 365, true, 'litigation_hold_s10', 'ACTIVE'
        )
        """,
        env,
    )

    req_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_erasure_request_open(
              {_sql_lit(subject_code)}, 'legal_order', {study_id}, NULL, {uid}, 'Hold test'
            )
            """,
            env,
        )
    )

    exec_hold = _psql(
        f"SELECT status, deleted_results_rows, deleted_objects, shredded_subject_keys "
        f"FROM omics_clinical.sp_erasure_request_execute({_sql_lit(tok)}, {req_id})",
        env,
    )
    assert exec_hold == "blocked_legal_hold|0|0|0"
    # Verify nothing was deleted or shredded.
    assert (
        _psql(
            f"SELECT count(*) FROM omics_clinical.results_clinical_record WHERE subject_code = {_sql_lit(subject_code)}",
            env,
        )
        == "1"
    )
    assert _psql(f"SELECT status FROM omics_clinical.stored_object WHERE id = {obj_id}", env) == "ACTIVE"
    assert _psql(f"SELECT status FROM portal.data_key WHERE data_key_id = {_sql_lit(dk_id)}", env) == "ACTIVE"

    # 2. Release S10 hold, place subject_legal_hold -> still blocked!
    _psql(
        f"""
        SELECT omics_clinical.sp_storage_retention_policy_upsert(
          {_sql_lit(pol_code)}, 'fastq', {loc_id}, 365, false, NULL, 'ACTIVE'
        )
        """,
        env,
    )
    _psql(
        f"""
        SELECT omics_clinical.sp_subject_legal_hold_set(
          {_sql_lit(subject_code)}, {study_id}, 'irb_audit_hold', true, {uid}
        )
        """,
        env,
    )
    exec_hold2 = _psql(
        f"SELECT status, deleted_results_rows, deleted_objects, shredded_subject_keys "
        f"FROM omics_clinical.sp_erasure_request_execute({_sql_lit(tok)}, {req_id})",
        env,
    )
    assert exec_hold2 == "blocked_legal_hold|0|0|0"

    # 3. Release subject_legal_hold -> Execute and Verify succeed!
    _psql(
        f"""
        SELECT omics_clinical.sp_subject_legal_hold_set(
          {_sql_lit(subject_code)}, {study_id}, 'released', false, {uid}
        )
        """,
        env,
    )
    exec_ok = _psql(
        f"SELECT status, deleted_results_rows, deleted_objects, shredded_subject_keys "
        f"FROM omics_clinical.sp_erasure_request_execute({_sql_lit(tok)}, {req_id})",
        env,
    )
    assert exec_ok == "executed|1|1|1"

    ver_ok = _psql(
        f"SELECT status, ledger_verify_failure_count FROM omics_clinical.sp_erasure_request_verify({_sql_lit(tok)}, {req_id})",
        env,
    )
    assert ver_ok == "verified|0"

    # Disable test retention policy so subsequent S10 tests on the shared CI DB stay isolated.
    _psql(
        f"""
        SELECT omics_clinical.sp_storage_retention_policy_upsert(
          {_sql_lit(pol_code)}, 'fastq', {loc_id}, 365, false, NULL, 'DISABLED'
        )
        """,
        env,
    )


def test_pg_o20_restore_drill_shred_replay_and_record(
    pg_phase_f_env: dict[str, str],
    tmp_path: Path,
) -> None:
    """HIPAA O20: Exercise restore drill on scratch DB — erase a subject (O19), simulate restoring
    pre-shred key state, replay portal.sp_replay_shred_ledger(), prove subject remains shredded and
    portal.fn_ledger_verify_all() == 0, and record platform/RestoreDrill via sp_session_restore_drill_record.
    """
    import psycopg

    env = pg_phase_f_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    uid, tok = _create_admin_session(env, tag=tag, scope_id=scope_id)

    subject_code = f"TST-{tag}"
    study_id = 9303
    inst_id = int(
        _psql(
            f"""INSERT INTO portal."Institutions" ("Name") VALUES ({_sql_lit('INST-' + tag)}) RETURNING "ID" """,
            env,
        )
    )
    assert _seed_validated_results_row(env, tag=tag, subject_code=subject_code, study_id=study_id) == 1

    # Insert an encrypted omics/Patient Meta object using G1.
    envelope_mod, kp_mod, mf_mod = _import_goliathapp_security()
    provider = _make_local_key_provider(kp_mod, tmp_path / "local-kek.json")
    conn = psycopg.connect(
        host=env["PGHOST"],
        port=env["PGPORT"],
        dbname=env["PGDATABASE"],
        user=env["PGUSER"],
        password=env["PGPASSWORD"],
    )
    try:
        pat_obj_id = mf_mod.meta_obj_insert_encrypted(
            conn,
            tok,
            "omics/Patient",
            {
                "Label": subject_code,
                "institution_id": inst_id,
                "name": subject_code,
                "external_id": f"EXT-{tag}",
                "year_born": 1981,
            },
            key_provider=provider,
            subject_ref=subject_code,
        )
        conn.commit()

        # Capture pre-shred wrapped key to simulate restoring an older backup.
        pre_shred_row = _psql(
            f"SELECT data_key_id, wrapped_key_b64 FROM portal.data_key WHERE subject_ref = {_sql_lit(subject_code)} LIMIT 1",
            env,
        )
        dk_id, pre_shred_wrapped = pre_shred_row.split("|")

        # Execute O19 erasure.
        req_id = int(
            _psql(
                f"SELECT omics_clinical.sp_erasure_request_open({_sql_lit(subject_code)}, 'retention_expiry', {study_id}, NULL, {uid}, 'O20 drill')",
                env,
            )
        )
        _psql(f"SELECT * FROM omics_clinical.sp_erasure_request_execute({_sql_lit(tok)}, {req_id})", env)
        _psql(f"SELECT * FROM omics_clinical.sp_erasure_request_verify({_sql_lit(tok)}, {req_id})", env)

        # Simulate restoring a pre-shred backup of portal.data_key while portal.shred_ledger holds the shred entry.
        _psql(
            f"""
            UPDATE portal.data_key
            SET status = 'ACTIVE',
                wrapped_key_b64 = {_sql_lit(pre_shred_wrapped)},
                destroyed_at_utc = NULL
            WHERE data_key_id = {_sql_lit(dk_id)}
            """,
            env,
        )
        assert _psql(f"SELECT status FROM portal.data_key WHERE data_key_id = {_sql_lit(dk_id)}", env) == "ACTIVE"

        # Run the O20 restore drill verifier (replays shred ledger, verifies all ledgers, records platform/RestoreDrill).
        mod = _load_restore_drill_module()
        drill_env = dict(env)
        # Ensure DB name satisfies scratch-DB guardrail if CI uses goliath_omics_ci (contains 'ci').
        report = mod.run_omics_restore_drill(
            env=drill_env,
            session_token=tok,
            drill_label=f"Omics O20 drill {tag}",
            measured_rpo_seconds=12,
            findings="O20 automated scratch restore drill passed",
            skip_apply=True,
        )
        assert report.passed is True
        assert report.shred_keys_replayed >= 1
        assert report.ledger_problems == 0
        assert report.security_meta_verified is True
        assert report.drill_obj_id is not None and report.drill_obj_id > 0

        # Confirm shredded subject stays permanently DESTROYED / SHREDDED after replay!
        assert _psql(f"SELECT status FROM portal.data_key WHERE data_key_id = {_sql_lit(dk_id)}", env) == "DESTROYED"
        assert (
            _psql(f"SELECT COALESCE(wrapped_key_b64, '') FROM portal.data_key WHERE data_key_id = {_sql_lit(dk_id)}", env)
            == ""
        )
        assert _psql(f"SELECT omics_clinical.fn_subject_erasure_read_state({_sql_lit(subject_code)})", env) == "shredded"

        after_replay = mf_mod.meta_obj_get_decrypted(conn, tok, pat_obj_id, key_provider=provider)
        assert after_replay["document"]["external_id"] == envelope_mod.SHREDDED_PLACEHOLDER
        assert after_replay["document"]["year_born"] == envelope_mod.SHREDDED_PLACEHOLDER
    finally:
        conn.close()
