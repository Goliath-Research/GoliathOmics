"""HIPAA Phase G (O18) Identity Vault (Option 3 only) tests:
  1. Results-tier separation: standard results-tier DB has zero vault schema/tables,
     zero vault Meta classes, and zero direct-identifier columns; vault apply script
     refuses results-tier/protected databases.
  2. Vault Meta & G1 restricted fields: separate scratch vault DB (GoliathApp +
     database/vault_schema/) registers omics/VaultSubject, omics/StudySubject,
     omics/ReidentificationLink, and omics/FileNameLink; all VaultSubject identifier
     fields and FileNameLink.original_filename have Sensitivity = 'restricted' and
     store AES-256-GCM ciphertext only in "Meta"."ObjValues" and "Meta"."ObjValuesHistory".
  3. omics/StudySubject.Assign: generates cryptographically random opaque study codes
     passing O22 checks (no 6+ consecutive decimal digits, unique per study).
  4. omics/ReidentificationLink.Reidentify & omics/VaultSubject.Shred:
     fails without step-up or justification, succeeds with step-up + justification
     (and optional active GoliathApp break-glass grant), appends immutable M3/M8
     audit ledger rows, fails closed after Shred, and preserves
     portal.fn_ledger_verify_all() == 0.
  5. omics/FileNameLink: maps restricted original_filename to opaque UUID v4 key in
     the vault only, requires step-up on Resolve, is audited, fails after Shred,
     and is absent from the results tier.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from shutil import which
from typing import Any, Iterator

import pytest

from methyl_domain.coded_ids import validate_sample_code

REPO_ROOT = Path(__file__).resolve().parents[1]
VAULT_SQL = REPO_ROOT / "database" / "vault_schema" / "01_omics_identity_vault.sql"
VAULT_APPLY_SH = REPO_ROOT / "scripts" / "apply_identity_vault_schema.sh"

VAULT_META_CLASSES = (
    "omics/VaultSubject",
    "omics/StudySubject",
    "omics/ReidentificationLink",
    "omics/FileNameLink",
)
VAULT_RESTRICTED_SUBJECT_FIELDS = (
    "date_of_birth",
    "email",
    "external_identifier",
    "full_name",
    "mrn",
    "phone",
)
DIRECT_IDENTIFIER_COLUMNS = (
    "full_name",
    "first_name",
    "last_name",
    "date_of_birth",
    "dob",
    "mrn",
    "ssn",
    "email",
    "phone",
    "address",
    "street_address",
)


def _safe_tag() -> str:
    """Letter-rich unique tag that can never form a 6-digit O22 MRN run."""
    parts = [uuid.uuid4().hex[:3], uuid.uuid4().hex[:3]]
    return f"G{parts[0]}V{parts[1]}".upper()


def _sql_lit(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _psql(sql: str, env: dict[str, str]) -> str:
    proc = subprocess.run(
        ["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", sql],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr or proc.stdout)
    return proc.stdout.strip()


def _import_goliathapp_security() -> tuple[Any, Any, Any]:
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


# ---------------------------------------------------------------------------
# Pure-Python static guardrails (separation + SQL + TLS policy)
# ---------------------------------------------------------------------------
def test_o18_vault_schema_never_registered_in_results_tier_scripts() -> None:
    domain_order = (REPO_ROOT / "scripts" / "domain_schema_order.sh").read_text(encoding="utf-8")
    legacy_apply = (REPO_ROOT / "workflow_engine" / "sql_pg" / "apply_schema.sh").read_text(encoding="utf-8")

    for forbidden in ("vault", "VaultSubject", "ReidentificationLink", "FileNameLink", "01_omics_identity_vault"):
        assert forbidden not in domain_order
        assert forbidden not in legacy_apply

    sql_text = VAULT_SQL.read_text(encoding="utf-8")
    assert "'sql_function'" not in sql_text
    assert "omics_clinical" in sql_text  # separation guard check only
    assert "identity_vault_separation_violation" in sql_text
    for cls in VAULT_META_CLASSES:
        assert cls in sql_text


def test_o18_vault_apply_script_refuses_weak_tls_and_results_db_names() -> None:
    base_env = {
        "PATH": os.environ.get("PATH", ""),
        "PGHOST": "localhost",
        "PGPORT": "5432",
        "PGUSER": "postgres",
        "PGPASSWORD": "dummy",
    }

    for weak_mode in ("disable", "allow", "prefer", "require"):
        proc = subprocess.run(
            ["bash", str(VAULT_APPLY_SH)],
            env={**base_env, "PGDATABASE": "goliath_omics_vault_test", "PGSSLMODE": weak_mode},
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode != 0
        assert "Refusing weak or unsupported PGSSLMODE" in proc.stderr

    for protected_db in ("GoliathOmics", "GoliathOmics_v2", "goliath_omics_ci", "postgres"):
        proc = subprocess.run(
            ["bash", str(VAULT_APPLY_SH)],
            env={**base_env, "PGDATABASE": protected_db, "PGSSLMODE": "verify-full"},
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode != 0
        assert "Refusing to apply Identity Vault schema to protected/results-tier database" in proc.stderr


# ---------------------------------------------------------------------------
# Live PostgreSQL 18 + TLS fixtures (results-tier DB + separate scratch vault DB)
# ---------------------------------------------------------------------------
def _base_pg_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("PGHOST", os.environ.get("POSTGRES_HOST", "localhost"))
    env.setdefault("PGPORT", os.environ.get("POSTGRES_PORT", "5432"))
    env.setdefault("PGUSER", os.environ.get("POSTGRES_USER", "postgres"))
    env.setdefault("PGDATABASE", os.environ.get("POSTGRES_DB", "goliath_omics_ci"))
    if env.get("POSTGRES_PASSWORD"):
        env["PGPASSWORD"] = env["POSTGRES_PASSWORD"]
    env.setdefault("PGPASSWORD", os.environ.get("PGPASSWORD", "methyl"))
    return env


def _app_sql_dir() -> Path:
    return Path(
        os.environ.get(
            "GOLIATH_APP_SQL_DIR",
            str(REPO_ROOT / "_goliathapp" / "workflow_engine" / "sql_pg"),
        )
    )


@pytest.fixture(scope="module")
def pg_results_tier_env() -> dict[str, str]:
    if not which("psql"):
        pytest.skip("psql not installed")
    app_sql = _app_sql_dir()
    omics_apply = REPO_ROOT / "workflow_engine" / "sql_pg" / "apply_schema.sh"
    if not (app_sql / "apply_schema.sh").is_file() or not omics_apply.is_file():
        pytest.skip("schema apply scripts missing")

    env = _base_pg_env()
    probe = subprocess.run(
        ["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", "SELECT 1"],
        env=env,
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        pytest.skip("PostgreSQL not reachable")

    subprocess.run(["bash", str(app_sql / "apply_schema.sh")], env=env, check=True, cwd=str(app_sql))
    subprocess.run(["bash", str(omics_apply)], env=env, check=True, cwd=str(omics_apply.parent))
    return env


@pytest.fixture(scope="module")
def pg_vault_env() -> Iterator[dict[str, str]]:
    if not which("psql"):
        pytest.skip("psql not installed")
    app_sql = _app_sql_dir()
    if not (app_sql / "apply_schema.sh").is_file():
        pytest.skip("GoliathApp apply_schema.sh missing")

    admin_env = _base_pg_env()
    admin_env["PGDATABASE"] = "postgres"
    probe = subprocess.run(
        ["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", "SELECT 1"],
        env=admin_env,
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        pytest.skip("PostgreSQL not reachable")

    vault_db = f"omics_identity_vault_scratch_{uuid.uuid4().hex[:8]}"
    _psql(f'CREATE DATABASE "{vault_db}"', admin_env)

    vault_env = {**admin_env, "PGDATABASE": vault_db}
    try:
        # Vault DB gets GoliathApp schema + Identity Vault schema ONLY (never omics_clinical).
        subprocess.run(["bash", str(app_sql / "apply_schema.sh")], env=vault_env, check=True, cwd=str(app_sql))
        # Apply twice to verify idempotency.
        subprocess.run(["bash", str(VAULT_APPLY_SH)], env=vault_env, check=True, cwd=str(REPO_ROOT))
        subprocess.run(["bash", str(VAULT_APPLY_SH)], env=vault_env, check=True, cwd=str(REPO_ROOT))
        yield vault_env
    finally:
        subprocess.run(
            [
                "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-c",
                f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = {_sql_lit(vault_db)} AND pid <> pg_backend_pid()",
            ],
            env=admin_env,
            check=False,
            capture_output=True,
        )
        subprocess.run(
            ["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-c", f'DROP DATABASE IF EXISTS "{vault_db}"'],
            env=admin_env,
            check=False,
            capture_output=True,
        )


def _create_scope(env: dict[str, str], tag: str) -> int:
    org_row = _psql(f"SELECT * FROM portal.sp_organization_create({_sql_lit('VaultOrg-' + tag)})", env)
    _org_id, scope_id_str = org_row.split("|")
    return int(scope_id_str)


def _create_vault_session(
    env: dict[str, str],
    *,
    tag: str,
    scope_id: int,
    with_step_up: bool = True,
) -> tuple[int, int, str]:
    email = f"vault-op-{tag.lower()}@goliath.example"
    uid = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Users" (email, "FullName", "Active")
            VALUES ({_sql_lit(email)}, {_sql_lit('VaultOp ' + tag)}, 1)
            RETURNING "ID"
            """,
            env,
        )
    )
    role_id = int(
        _psql("""SELECT "ID" FROM "RBAC"."Roles" WHERE "Name" = 'god_architect' LIMIT 1""", env)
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

    tok = f"vault-tok-{tag}"
    auth_ts = "now()" if with_step_up else "now() - interval '2 hours'"
    mfa_flag = "true" if with_step_up else "false"
    sess_id = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Sessions" (
              "UserID", "Created", "ActiveScopeID", "AuthenticatedAtUtc", "MfaVerified"
            )
            VALUES ({uid}, now(), {scope_id}, {auth_ts}, {mfa_flag})
            RETURNING "ID"
            """,
            env,
        )
    )
    _psql(
        f"""INSERT INTO "RBAC"."Session_Roles" ("SessionID", "RoleID") VALUES ({sess_id}, {role_id})""",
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
    if with_step_up:
        _psql(
            f"""
            SELECT * FROM portal.sp_session_record_step_up(
              {_sql_lit(tok)}, ARRAY['mfa'], 'urn:mfa', now()
            )
            """,
            env,
        )
    return uid, sess_id, tok


def _connect_psycopg(env: dict[str, str]) -> Any:
    import psycopg

    kwargs: dict[str, Any] = {
        "host": env["PGHOST"],
        "port": env["PGPORT"],
        "dbname": env["PGDATABASE"],
        "user": env["PGUSER"],
        "password": env["PGPASSWORD"],
    }
    if env.get("PGSSLMODE"):
        kwargs["sslmode"] = env["PGSSLMODE"]
    if env.get("PGSSLROOTCERT"):
        kwargs["sslrootcert"] = env["PGSSLROOTCERT"]
    return psycopg.connect(**kwargs)


# ---------------------------------------------------------------------------
# 1. Results-tier separation guard test
# ---------------------------------------------------------------------------
def test_pg_o18_results_tier_has_zero_vault_tables_classes_or_identifier_columns(
    pg_results_tier_env: dict[str, str],
) -> None:
    env = pg_results_tier_env

    # Zero omics_vault schema or tables in the results-tier database.
    vault_schema_count = int(
        _psql(
            "SELECT count(*) FROM information_schema.schemata WHERE schema_name = 'omics_vault'",
            env,
        )
    )
    assert vault_schema_count == 0

    vault_table_count = int(
        _psql(
            """
            SELECT count(*)
            FROM information_schema.tables
            WHERE table_schema = 'omics_vault'
               OR table_name IN ('vault_subject', 'study_subject', 'reidentification_link', 'file_name_link', 'reidentification_audit_ledger')
            """,
            env,
        )
    )
    assert vault_table_count == 0

    # Zero vault Meta classes in results-tier "Meta"."Classes".
    cls_list = ", ".join(_sql_lit(c) for c in VAULT_META_CLASSES)
    vault_meta_count = int(
        _psql(f'SELECT count(*) FROM "Meta"."Classes" WHERE "Name" IN ({cls_list})', env)
    )
    assert vault_meta_count == 0

    # Zero direct-identifier columns on omics_clinical.* tables or portal."Patients".
    id_col_list = ", ".join(_sql_lit(c) for c in DIRECT_IDENTIFIER_COLUMNS)
    direct_id_cols = _psql(
        f"""
        SELECT COALESCE(string_agg(table_schema || '.' || table_name || '.' || column_name, ','), '')
        FROM information_schema.columns
        WHERE (
            table_schema = 'omics_clinical'
            OR (table_schema = 'portal' AND table_name = 'Patients')
          )
          AND lower(column_name) IN ({id_col_list})
        """,
        env,
    )
    assert direct_id_cols == "", f"Unexpected direct-identifier columns in results tier: {direct_id_cols}"

    # Applying 01_omics_identity_vault.sql directly onto the results-tier DB MUST fail closed.
    proc = subprocess.run(
        ["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-f", str(VAULT_SQL)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "identity_vault_separation_violation" in proc.stderr


# ---------------------------------------------------------------------------
# 2. Vault Meta classes & G1 restricted field encryption
# ---------------------------------------------------------------------------
def test_pg_o18_vault_meta_and_restricted_fields_store_ciphertext_only(
    pg_vault_env: dict[str, str],
    tmp_path: Path,
) -> None:
    env = pg_vault_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    _uid, _sess_id, tok = _create_vault_session(env, tag=tag, scope_id=scope_id, with_step_up=True)

    # Confirm vault DB has NO omics_clinical schema (strict separation in both directions).
    assert _psql("SELECT count(*) FROM information_schema.schemata WHERE schema_name = 'omics_clinical'", env) == "0"

    # Confirm all 4 vault Meta classes exist with AuditReads = true.
    cls_list = ", ".join(_sql_lit(c) for c in VAULT_META_CLASSES)
    audited_classes = _psql(
        f"""
        SELECT string_agg("Name", ',' ORDER BY "Name")
        FROM "Meta"."Classes"
        WHERE "Name" IN ({cls_list}) AND "AuditReads" = true
        """,
        env,
    )
    assert audited_classes == ",".join(sorted(VAULT_META_CLASSES))

    # Confirm all VaultSubject identifier fields and FileNameLink.original_filename are 'restricted'.
    vs_restricted = _psql(
        """
        SELECT string_agg(f."Name", ',' ORDER BY f."Name")
        FROM "Meta"."Fields" f
        JOIN "Meta"."Classes" c ON c."ID" = f."ClassID"
        WHERE c."Name" = 'omics/VaultSubject' AND f."Sensitivity" = 'restricted'
        """,
        env,
    )
    assert vs_restricted == ",".join(VAULT_RESTRICTED_SUBJECT_FIELDS)

    fn_restricted = _psql(
        """
        SELECT string_agg(f."Name", ',' ORDER BY f."Name")
        FROM "Meta"."Fields" f
        JOIN "Meta"."Classes" c ON c."ID" = f."ClassID"
        WHERE c."Name" = 'omics/FileNameLink' AND f."Sensitivity" = 'restricted'
        """,
        env,
    )
    assert fn_restricted == "original_filename"

    # Confirm all vault methods use ImplKind = 'sql' and step-up flags are set.
    step_up_methods = _psql(
        f"""
        SELECT string_agg(c."Name" || '.' || m."Name", ',' ORDER BY c."Name", m."Name")
        FROM "Meta"."Methods" m
        JOIN "Meta"."Classes" c ON c."ID" = m."ClassID"
        WHERE c."Name" IN ({cls_list})
          AND m."ImplKind" = 'sql'
          AND m."RequiresStepUp" = true
        """,
        env,
    )
    assert step_up_methods == "omics/FileNameLink.Resolve,omics/ReidentificationLink.Reidentify,omics/VaultSubject.Shred"

    # Direct plaintext write to omics/VaultSubject restricted field MUST fail via G1 trigger.
    with pytest.raises(RuntimeError, match="AES-256-GCM ciphertext envelope"):
        _psql(
            f"""
            SELECT * FROM omics_vault.sp_vault_subject_create(
              {_sql_lit(tok)},
              {_sql_lit('VS-' + tag)},
              jsonb_build_object('full_name', 'Jane Doe Plaintext')
            )
            """,
            env,
        )

    # Encrypted write via GoliathApp G1 meta_obj_insert_encrypted stores ciphertext ONLY
    # in both "Meta"."ObjValues" and "Meta"."ObjValuesHistory".
    envelope_mod, kp_mod, mf_mod = _import_goliathapp_security()
    provider = _make_local_key_provider(kp_mod, tmp_path / "vault-kek.json")
    subject_ref = f"VS-{tag}"
    secrets = {
        "full_name": f"Alice Example {tag}",
        "date_of_birth": "1981-04-19",
        "mrn": f"MRN-{tag}-8821",
        "email": f"alice.{tag.lower()}@example.org",
        "phone": "+1-555-019-2834",
        "external_identifier": f"HOSP-EXT-{tag}",
    }

    conn = _connect_psycopg(env)
    try:
        meta_obj_id = mf_mod.meta_obj_insert_encrypted(
            conn,
            tok,
            "omics/VaultSubject",
            {
                "Label": subject_ref,
                "subject_ref": subject_ref,
                "status": "ACTIVE",
                "created_at_utc": "2026-12-12T00:00:00Z",
                **secrets,
            },
            key_provider=provider,
            subject_ref=subject_ref,
        )
        conn.commit()

        _psql(
            f"""
            SELECT * FROM omics_vault.sp_vault_subject_create(
              {_sql_lit(tok)},
              {_sql_lit(subject_ref)},
              NULL,
              {meta_obj_id}
            )
            """,
            env,
        )

        vs_cls_id = int(_psql("""SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = 'omics/VaultSubject'""", env))
        raw_obj = _psql(
            f"""SELECT "Data"::text FROM "Meta"."ObjValues" WHERE "ObjID" = {meta_obj_id} AND "ClassID" = {vs_cls_id}""",
            env,
        )
        raw_hist = _psql(
            f"""
            SELECT COALESCE(string_agg("DataAfter"::text, E'\\n'), '')
            FROM "Meta"."ObjValuesHistory"
            WHERE "ObjID" = {meta_obj_id} AND "DataAfter" IS NOT NULL
            """,
            env,
        )
        parsed_obj = json.loads(raw_obj)
        for field_name, secret_val in secrets.items():
            assert secret_val not in raw_obj
            assert secret_val not in raw_hist
            assert envelope_mod.is_encrypted_envelope(parsed_obj[field_name])

        # Authorized read decrypts all restricted identifier fields.
        decrypted = mf_mod.meta_obj_get_decrypted(conn, tok, meta_obj_id, key_provider=provider)
        for field_name, secret_val in secrets.items():
            assert decrypted["document"][field_name] == secret_val
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 3. omics/StudySubject.Assign: random opaque O22-compliant study codes
# ---------------------------------------------------------------------------
def test_pg_o18_study_subject_assign_generates_random_o22_codes(
    pg_vault_env: dict[str, str],
) -> None:
    env = pg_vault_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    _uid, _sess_id, tok = _create_vault_session(env, tag=tag, scope_id=scope_id, with_step_up=True)

    study_code = f"STUDY_{tag}"
    codes: set[str] = set()
    first_vs_id = 0
    first_code = ""

    for idx in range(5):
        vs_row = _psql(
            f"SELECT vault_subject_id FROM omics_vault.sp_vault_subject_create({_sql_lit(tok)})",
            env,
        )
        vs_id = int(vs_row)
        assign_row = _psql(
            f"""
            SELECT study_subject_id, reidentification_link_id, subject_code
            FROM omics_vault.sp_study_subject_assign({_sql_lit(tok)}, {vs_id}, {_sql_lit(study_code)}, 'SUB')
            """,
            env,
        )
        _ss_id, _rl_id, subject_code = assign_row.split("|")
        if idx == 0:
            first_vs_id = vs_id
            first_code = subject_code

        # Must pass both SQL O22 check and Python O5/O22 coded_ids validator, with zero 6+ digit runs.
        assert _psql(f"SELECT COALESCE(omics_vault.fn_check_study_subject_code({_sql_lit(subject_code)}), '')", env) == ""
        assert validate_sample_code(subject_code) == subject_code
        assert re.search(r"[0-9]{6,}", subject_code) is None
        codes.add(subject_code)

    assert len(codes) == 5

    # Re-assigning the same (study_code, vault_subject_id) is idempotent and returns the same code.
    repeat_code = _psql(
        f"""
        SELECT subject_code
        FROM omics_vault.sp_study_subject_assign({_sql_lit(tok)}, {first_vs_id}, {_sql_lit(study_code)}, 'SUB')
        """,
        env,
    )
    assert repeat_code == first_code


# ---------------------------------------------------------------------------
# 4. omics/ReidentificationLink.Reidentify (step-up, justification, break-glass,
#    immutable ledger, Shred fail-closed, fn_ledger_verify_all() == 0)
# ---------------------------------------------------------------------------
def test_pg_o18_reidentify_requires_step_up_justification_audits_and_fails_after_shred(
    pg_vault_env: dict[str, str],
    tmp_path: Path,
) -> None:
    env = pg_vault_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    _uid_ok, _sess_ok, tok_step_up = _create_vault_session(env, tag=tag + "A", scope_id=scope_id, with_step_up=True)
    _uid_no, _sess_no, tok_no_step_up = _create_vault_session(env, tag=tag + "B", scope_id=scope_id, with_step_up=False)

    envelope_mod, kp_mod, mf_mod = _import_goliathapp_security()
    provider = _make_local_key_provider(kp_mod, tmp_path / "reid-kek.json")
    subject_ref = f"VS-{tag}"
    study_code = f"REID_{tag}"

    conn = _connect_psycopg(env)
    try:
        meta_obj_id = mf_mod.meta_obj_insert_encrypted(
            conn,
            tok_step_up,
            "omics/VaultSubject",
            {
                "Label": subject_ref,
                "subject_ref": subject_ref,
                "status": "ACTIVE",
                "created_at_utc": "2026-12-12T00:00:00Z",
                "full_name": f"Bob Subject {tag}",
                "mrn": f"MRN-{tag}-4410",
            },
            key_provider=provider,
            subject_ref=subject_ref,
        )
        conn.commit()

        vs_id = int(
            _psql(
                f"""
                SELECT vault_subject_id
                FROM omics_vault.sp_vault_subject_create({_sql_lit(tok_step_up)}, {_sql_lit(subject_ref)}, NULL, {meta_obj_id})
                """,
                env,
            )
        )
        subject_code = _psql(
            f"""
            SELECT subject_code
            FROM omics_vault.sp_study_subject_assign({_sql_lit(tok_step_up)}, {vs_id}, {_sql_lit(study_code)}, 'SUB')
            """,
            env,
        )

        # 4a. Fails WITHOUT step-up authentication (GS428).
        with pytest.raises(RuntimeError, match="step_up_required"):
            _psql(
                f"""
                SELECT * FROM omics_vault.sp_reidentification_link_reidentify(
                  {_sql_lit(tok_no_step_up)},
                  {_sql_lit(study_code)},
                  {_sql_lit(subject_code)},
                  'Authorized clinical follow-up per IRB protocol amendment'
                )
                """,
                env,
            )

        # 4b. Fails WITHOUT justification or with PHI pasted into justification.
        with pytest.raises(RuntimeError, match="justification_required"):
            _psql(
                f"""
                SELECT * FROM omics_vault.sp_reidentification_link_reidentify(
                  {_sql_lit(tok_step_up)},
                  {_sql_lit(study_code)},
                  {_sql_lit(subject_code)},
                  '   '
                )
                """,
                env,
            )

        with pytest.raises(RuntimeError, match="justification_contains_phi_pattern"):
            _psql(
                f"""
                SELECT * FROM omics_vault.sp_reidentification_link_reidentify(
                  {_sql_lit(tok_step_up)},
                  {_sql_lit(study_code)},
                  {_sql_lit(subject_code)},
                  'Re-identifying subject with SSN 123-45-6789 for follow-up'
                )
                """,
                env,
            )

        # 4c. Fails with invalid break-glass grant ID.
        with pytest.raises(RuntimeError, match="break_glass_grant_invalid"):
            _psql(
                f"""
                SELECT * FROM omics_vault.sp_reidentification_link_reidentify(
                  {_sql_lit(tok_step_up)},
                  {_sql_lit(study_code)},
                  {_sql_lit(subject_code)},
                  'Authorized emergency clinical safety re-identification',
                  999999
                )
                """,
                env,
            )

        # 4d. Succeeds WITH step-up + valid justification and appends immutable audit ledger row.
        reid_row = _psql(
            f"""
            SELECT vault_subject_id, vault_subject_meta_obj_id, subject_ref, audit_id
            FROM omics_vault.sp_reidentification_link_reidentify(
              {_sql_lit(tok_step_up)},
              {_sql_lit(study_code)},
              {_sql_lit(subject_code)},
              'Authorized clinical safety callback per IRB approval'
            )
            """,
            env,
        )
        r_vs_id, r_meta_obj_id, r_ref, r_audit_id = reid_row.split("|")
        assert int(r_vs_id) == vs_id
        assert int(r_meta_obj_id) == meta_obj_id
        assert r_ref == subject_ref

        # Audit ledger row is immutable (UPDATE and DELETE rejected by portal ledger guard).
        with pytest.raises(RuntimeError):
            _psql(
                f"UPDATE omics_vault.reidentification_audit_ledger SET justification = 'tampered' WHERE audit_id = {int(r_audit_id)}",
                env,
            )
        with pytest.raises(RuntimeError):
            _psql(
                f"DELETE FROM omics_vault.reidentification_audit_ledger WHERE audit_id = {int(r_audit_id)}",
                env,
            )

        # 4e. Succeeds WITH an active GoliathApp break-glass grant on a break-glass session
        #     and records grant_id on the audit row.
        _uid_bg, _sess_bg, tok_bg = _create_vault_session(env, tag=tag + "BG", scope_id=scope_id, with_step_up=True)
        bg_row = _psql(
            f"""
            SELECT grant_id
            FROM portal.sp_session_break_glass_activate(
              {_sql_lit(tok_bg)},
              'Emergency patient safety re-identification under IRB protocol',
              1800
            )
            """,
            env,
        )
        bg_grant_id = int(bg_row)
        bg_reid = _psql(
            f"""
            SELECT break_glass_grant_id, audit_id
            FROM omics_vault.sp_reidentification_link_reidentify(
              {_sql_lit(tok_bg)},
              {_sql_lit(study_code)},
              {_sql_lit(subject_code)},
              'Emergency patient safety callback under break-glass grant',
              {bg_grant_id}
            )
            """,
            env,
        )
        recorded_bg_id, _bg_audit_id = bg_reid.split("|")
        assert int(recorded_bg_id) == bg_grant_id

        # 4f. Shred subject via omics/VaultSubject.Shred (invokes portal.sp_session_shred_subject).
        shred_row = _psql(
            f"""
            SELECT keys_shredded, shredded_at_utc IS NOT NULL
            FROM omics_vault.sp_vault_subject_shred(
              {_sql_lit(tok_step_up)},
              {vs_id},
              'Subject withdrew consent under HIPAA right to erasure'
            )
            """,
            env,
        )
        keys_shredded_str, has_ts = shred_row.split("|")
        assert int(keys_shredded_str) >= 1
        assert has_ts == "t"

        # Reidentify MUST fail closed after Shred.
        with pytest.raises(RuntimeError, match="vault_subject_shredded"):
            _psql(
                f"""
                SELECT * FROM omics_vault.sp_reidentification_link_reidentify(
                  {_sql_lit(tok_step_up)},
                  {_sql_lit(study_code)},
                  {_sql_lit(subject_code)},
                  'Post-shred re-identification attempt must fail closed'
                )
                """,
                env,
            )

        # Decryption of shredded VaultSubject returns SHREDDED_PLACEHOLDER.
        post_shred = mf_mod.meta_obj_get_decrypted(conn, tok_step_up, meta_obj_id, key_provider=provider)
        assert post_shred["document"]["full_name"] == envelope_mod.SHREDDED_PLACEHOLDER
        assert post_shred["document"]["mrn"] == envelope_mod.SHREDDED_PLACEHOLDER

        # Every registered ledger (including omics_vault.reidentification_audit_ledger & portal.shred_ledger) verifies cleanly.
        assert _psql("SELECT count(*) FROM portal.fn_ledger_verify_all()", env) == "0"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 5. omics/FileNameLink: restricted original_filename -> UUID key in vault only
# ---------------------------------------------------------------------------
def test_pg_o18_file_name_link_maps_restricted_filename_requires_step_up_and_absent_from_results(
    pg_vault_env: dict[str, str],
    pg_results_tier_env: dict[str, str],
    tmp_path: Path,
) -> None:
    env = pg_vault_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    _uid_ok, _sess_ok, tok_step_up = _create_vault_session(env, tag=tag + "C", scope_id=scope_id, with_step_up=True)
    _uid_no, _sess_no, tok_no_step_up = _create_vault_session(env, tag=tag + "D", scope_id=scope_id, with_step_up=False)

    envelope_mod, kp_mod, mf_mod = _import_goliathapp_security()
    provider = _make_local_key_provider(kp_mod, tmp_path / "fn-kek.json")

    study_code = f"FNSTUDY_{tag}"
    vs_id = int(
        _psql(f"SELECT vault_subject_id FROM omics_vault.sp_vault_subject_create({_sql_lit(tok_step_up)})", env)
    )
    subject_code = _psql(
        f"""
        SELECT subject_code
        FROM omics_vault.sp_study_subject_assign({_sql_lit(tok_step_up)}, {vs_id}, {_sql_lit(study_code)}, 'SUB')
        """,
        env,
    )
    uuid_key = f"{study_code}/{uuid.uuid4()}.fastq.gz"
    original_filename = f"Jane_Doe_DOB_19800101_R1_{tag}.fastq.gz"

    # Plaintext original_filename MUST be rejected by GoliathApp G1 trigger.
    with pytest.raises(RuntimeError, match="AES-256-GCM ciphertext envelope"):
        _psql(
            f"""
            SELECT * FROM omics_vault.sp_file_name_link_register(
              {_sql_lit(tok_step_up)},
              {_sql_lit(study_code)},
              {_sql_lit(subject_code)},
              {_sql_lit(uuid_key)},
              to_jsonb({_sql_lit(original_filename)}::text)
            )
            """,
            env,
        )

    conn = _connect_psycopg(env)
    try:
        fn_meta_obj_id = mf_mod.meta_obj_insert_encrypted(
            conn,
            tok_step_up,
            "omics/FileNameLink",
            {
                "Label": uuid_key,
                "original_filename": original_filename,
                "object_uuid_key": uuid_key,
                "study_code": study_code,
                "subject_code": subject_code,
                "created_at_utc": "2026-12-12T00:00:00Z",
            },
            key_provider=provider,
            subject_ref=subject_code,
        )
        conn.commit()

        _psql(
            f"""
            SELECT * FROM omics_vault.sp_file_name_link_register(
              {_sql_lit(tok_step_up)},
              {_sql_lit(study_code)},
              {_sql_lit(subject_code)},
              {_sql_lit(uuid_key)},
              NULL,
              {fn_meta_obj_id}
            )
            """,
            env,
        )

        # Verify raw ObjValues and ObjValuesHistory store ciphertext only (zero plaintext filename).
        fn_cls_id = int(_psql("""SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = 'omics/FileNameLink'""", env))
        raw_obj = _psql(
            f"""SELECT "Data"::text FROM "Meta"."ObjValues" WHERE "ObjID" = {fn_meta_obj_id} AND "ClassID" = {fn_cls_id}""",
            env,
        )
        assert original_filename not in raw_obj
        assert envelope_mod.is_encrypted_envelope(json.loads(raw_obj)["original_filename"])

        # Resolve MUST fail without step-up.
        with pytest.raises(RuntimeError, match="step_up_required"):
            _psql(
                f"""
                SELECT * FROM omics_vault.sp_file_name_link_resolve(
                  {_sql_lit(tok_no_step_up)},
                  {_sql_lit(study_code)},
                  {_sql_lit(uuid_key)},
                  'Audit reconciliation of partner-submitted FASTQ filename'
                )
                """,
                env,
            )

        # Resolve succeeds WITH step-up + justification and writes an immutable audit row.
        res_row = _psql(
            f"""
            SELECT meta_obj_id, subject_code, audit_id
            FROM omics_vault.sp_file_name_link_resolve(
              {_sql_lit(tok_step_up)},
              {_sql_lit(study_code)},
              {_sql_lit(uuid_key)},
              'Audit reconciliation of partner-submitted FASTQ filename'
            )
            """,
            env,
        )
        r_meta_id, r_sub_code, r_audit_id = res_row.split("|")
        assert int(r_meta_id) == fn_meta_obj_id
        assert r_sub_code == subject_code
        assert int(r_audit_id) > 0

        decrypted = mf_mod.meta_obj_get_decrypted(conn, tok_step_up, fn_meta_obj_id, key_provider=provider)
        assert decrypted["document"]["original_filename"] == original_filename

        # Ledger verification passes with 0 problems.
        assert _psql("SELECT count(*) FROM portal.fn_ledger_verify_all()", env) == "0"
    finally:
        conn.close()

    # Confirm omics/FileNameLink is completely absent from the results-tier database.
    assert (
        _psql("""SELECT count(*) FROM "Meta"."Classes" WHERE "Name" = 'omics/FileNameLink'""", pg_results_tier_env)
        == "0"
    )
