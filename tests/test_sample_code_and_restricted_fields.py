"""Tests for PR-C: server-generated SampleCode, duplicate sample_name consolidation on
SequencingRun/AlignmentResult, G1 source encryption of Sample restricted fields
(`sample_name`, `age`, `height`, `weight`, `extras`), fail-closed writes, masked views,
history exclusion, idempotent migration, and gated drop script.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
from pathlib import Path
from shutil import which
import subprocess
import sys
from typing import Any, Optional
import uuid

import psycopg
import pytest

from goliath_app.security.envelope import REDACTED_PLACEHOLDER, is_encrypted_envelope
from goliath_app.security.key_providers import (
    KeyProvider,
    KeyProviderSecurityError,
    LocalKeyProvider,
    WrappedKeyResult,
)
from goliath_omics.security.sample_restricted import (
    SAMPLE_RESTRICTED_FIELDS,
    migrate_sample_restricted_fields,
    read_sample_meta_decrypted,
    write_sample_restricted_fields,
)
from goliath_omics.seed.meta_classes import CLINICAL_FIELD_SENSITIVITY, META_CLASS_SPECS
from goliath_omics.semantic.catalog import (
    ALIGNMENT_RESULT_ENTITY,
    SAMPLE_ENTITY,
    SEQUENCING_RUN_ENTITY,
)
from goliath_omics.semantic.models import AlignmentResultRow, SampleRow, SequencingRunRow

REPO_ROOT = Path(__file__).resolve().parents[1]


def _safe_tag() -> str:
    return f"S{uuid.uuid4().hex[:3]}K{uuid.uuid4().hex[:3]}".upper()


def _sql_lit(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _make_local_key_provider(path: Path) -> LocalKeyProvider:
    kek = base64.b64encode(os.urandom(32)).decode("ascii")
    path.write_text(
        json.dumps({"active_version": "v1", "keys": {"v1": kek}}),
        encoding="utf-8",
    )
    return LocalKeyProvider(path)


class _SpyRefusingKeyProvider(KeyProvider):
    provider_kind = "local"

    def active_kek_version(self) -> str:
        raise AssertionError("unauthorized read must not inspect KEK")

    def wrap_key(self, data_key_bytes: bytes, *, aad: bytes = b"") -> WrappedKeyResult:
        raise AssertionError("unauthorized read must not wrap keys")

    def unwrap_key(
        self,
        wrapped_key_b64: str,
        *,
        kek_version: str,
        data_key_id: Optional[str] = None,
        aad: bytes = b"",
    ) -> bytes:
        raise AssertionError("unauthorized read must not unwrap keys")

    def rotate_kek(self) -> str:
        raise AssertionError("unauthorized read must not rotate keys")

    def destroy_key(self, data_key_id: str) -> None:
        raise AssertionError("unauthorized read must not destroy keys")


def _load_drop_script() -> Any:
    path = REPO_ROOT / "scripts" / "drop_deprecated_sample_name_duplicates.py"
    spec = importlib.util.spec_from_file_location("drop_deprecated_sample_name_duplicates", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Pure-Python unit tests
# ---------------------------------------------------------------------------
def test_sample_meta_and_semantic_definitions_classify_code_and_restricted_fields() -> None:
    sample_cls = next(c for c in META_CLASS_SPECS if c["class_name"] == "omics/Sample")
    field_names = {f["name"] for f in sample_cls["fields"]}
    assert {"sample_code", "sample_name", "age", "height", "weight", "extras", "bmi", "stage"} <= field_names

    for fld in SAMPLE_RESTRICTED_FIELDS:
        assert CLINICAL_FIELD_SENSITIVITY[("omics/Sample", fld)] == "restricted"
    assert CLINICAL_FIELD_SENSITIVITY[("omics/Sample", "bmi")] == "sensitive"
    assert CLINICAL_FIELD_SENSITIVITY[("omics/Sample", "stage")] == "sensitive"
    assert ("omics/Sample", "sample_code") not in CLINICAL_FIELD_SENSITIVITY

    sample_attrs = {a.code: a for a in SAMPLE_ENTITY.attributes}
    assert sample_attrs["sample_code"].role == "list"
    assert sample_attrs["sample_code"].sensitivity == "none"
    assert sample_attrs["sample_name"].sensitivity == "restricted"
    assert sample_attrs["age"].sensitivity == "restricted"

    for ent in (SEQUENCING_RUN_ENTITY, ALIGNMENT_RESULT_ENTITY):
        attrs = {a.code: a for a in ent.attributes}
        assert attrs["sample_code"].role == "list"
        assert attrs["sample_code"].sensitivity == "none"
        assert attrs["sample_name"].sensitivity == "restricted"
        assert attrs["sample_name"].role == "detail"

    assert list(SampleRow.model_fields.keys())[-1] == "sample_code"
    assert list(SequencingRunRow.model_fields.keys())[-1] == "sample_code"
    assert list(AlignmentResultRow.model_fields.keys())[-1] == "sample_code"


# ---------------------------------------------------------------------------
# PostgreSQL integration tests
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def pg_sample_env() -> dict[str, str]:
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


def _connect(env: dict[str, str]) -> psycopg.Connection[Any]:
    return psycopg.connect(
        host=env["PGHOST"],
        port=int(env["PGPORT"]),
        dbname=env["PGDATABASE"],
        user=env["PGUSER"],
        password=env["PGPASSWORD"],
    )


def _create_scope(env: dict[str, str], tag: str) -> int:
    org_row = _psql(f"SELECT * FROM portal.sp_organization_create({_sql_lit('Org-' + tag)})", env)
    _org_id, scope_id_str = org_row.split("|")
    return int(scope_id_str)


def _create_session(
    env: dict[str, str],
    *,
    tag: str,
    scope_id: int,
    permissions: list[str],
    role_prefix: str,
) -> tuple[int, str]:
    email = f"{role_prefix}-{tag.lower()}@goliath.example"
    uid = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Users" (email, "FullName", "Active")
            VALUES ({_sql_lit(email)}, {_sql_lit(role_prefix + ' ' + tag)}, 1)
            RETURNING "ID"
            """,
            env,
        )
    )
    role_id = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Roles" ("Name", "BypassScope")
            VALUES ({_sql_lit(role_prefix + '_' + tag.lower())}, false)
            RETURNING "ID"
            """,
            env,
        )
    )
    perm_list = ", ".join(_sql_lit(p) for p in permissions)
    _psql(
        f"""
        INSERT INTO "RBAC"."Role_Permissions" ("RoleID", "PermissionID")
        SELECT {role_id}, p."ID"
        FROM "RBAC"."Permissions" p
        WHERE p."Name" IN ({perm_list})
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
        VALUES (-{uid}, {uid}, {role_id}, {scope_id}, true, NULL, false)
        ON CONFLICT DO NOTHING
        """,
        env,
    )
    tok = f"tok-{role_prefix}-{tag}"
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
        f'INSERT INTO "RBAC"."Session_Roles" ("SessionID", "RoleID") VALUES ({sess_id}, {role_id})',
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
    return uid, tok


def _create_institution_and_patient(env: dict[str, str], tag: str, admin_uid: int) -> int:
    inst_id = int(
        _psql(
            f'INSERT INTO portal."Institutions" ("Name") VALUES ({_sql_lit("Inst-" + tag)}) RETURNING "ID"',
            env,
        )
    )
    _psql(
        f"""
        SELECT omics_clinical.sp_institution_code_attest(
          {inst_id}, {admin_uid}, 'v1', true, true, true,
          now() + interval '365 days', {_sql_lit('b' * 64)}
        )
        """,
        env,
    )
    pat_id = int(
        _psql(
            f"""
            INSERT INTO portal."Patients" ("InstitutionID", "Name", "Sex")
            VALUES ({inst_id}, {_sql_lit('PT-' + tag)}, 'F')
            RETURNING "ID"
            """,
            env,
        )
    )
    return pat_id


def test_pg_sample_code_generation_fail_closed_writes_encrypt_decrypt_and_history_exclusion(
    pg_sample_env: dict[str, str],
    tmp_path: Path,
) -> None:
    tag = _safe_tag()
    scope_id = _create_scope(pg_sample_env, tag)
    admin_uid, admin_tok = _create_session(
        pg_sample_env,
        tag=f"A{tag}",
        scope_id=scope_id,
        permissions=[
            "platform.security.admin",
            "meta.object.read",
            "meta.object.write",
            "meta.schema.read",
            "meta.restricted.read",
        ],
        role_prefix="smp_admin",
    )
    _reader_uid, reader_tok = _create_session(
        pg_sample_env,
        tag=f"R{tag}",
        scope_id=scope_id,
        permissions=["meta.object.read", "meta.schema.read"],
        role_prefix="smp_reader",
    )
    pat_id = _create_institution_and_patient(pg_sample_env, tag, admin_uid)
    kp = _make_local_key_provider(tmp_path / "kek.json")

    # 1. Server-generated unique SampleCode via semantic create.
    row1 = _psql(
        f"""
        SELECT sample_id, sample_code, sample_name, age, bmi, stage
        FROM omics_clinical.fn_semantic_sample_create(
          {admin_uid},
          jsonb_build_object('patient_id', {pat_id}, 'bmi', 24.5, 'stage', 'II')
        )
        """,
        pg_sample_env,
    )
    s1_id_str, s1_code, s1_name, s1_age, s1_bmi, s1_stage = row1.split("|")
    s1_id = int(s1_id_str)
    assert s1_code.startswith("SMP-")
    assert s1_name == ""
    assert s1_age == ""
    assert float(s1_bmi) == pytest.approx(24.5)
    assert s1_stage == "II"

    row2 = _psql(
        f"""
        SELECT sample_id, sample_code
        FROM omics_clinical.fn_semantic_sample_create(
          {admin_uid},
          jsonb_build_object('patient_id', {pat_id})
        )
        """,
        pg_sample_env,
    )
    _s2_id, s2_code = row2.split("|")
    assert s2_code.startswith("SMP-") and s2_code != s1_code

    # 2. Fail-closed SQL trigger & semantic create refuse plaintext restricted fields.
    for col, val_sql in (
        ('"SampleName"', "'LabLabel-1'"),
        ('"Age"', "54"),
        ('"Height"', "172"),
        ('"Weight"', "70"),
        ('"Extras"', "'{\"note\":\"phi\"}'::jsonb"),
    ):
        with pytest.raises(RuntimeError, match="restricted_plaintext_forbidden"):
            _psql(
                f'INSERT INTO portal."Samples" ("PatientID", {col}) VALUES ({pat_id}, {val_sql})',
                pg_sample_env,
            )

    for key, val_json in (
        ("sample_name", '"LabLabel-1"'),
        ("age", "54"),
        ("height", "172"),
        ("weight", "70"),
        ("extras", '{"note": "phi"}'),
    ):
        with pytest.raises(RuntimeError, match="restricted_field_requires_g1_encryption"):
            _psql(
                f"""
                SELECT * FROM omics_clinical.fn_semantic_sample_create(
                  {admin_uid},
                  ('{{"patient_id": {pat_id}, "{key}": {val_json}}}')::jsonb
                )
                """,
                pg_sample_env,
            )

    # 3. Fail-closed Python writer when KEK is missing or local in production.
    with _connect(pg_sample_env) as conn:
        with pytest.raises(KeyProviderSecurityError):
            write_sample_restricted_fields(
                conn, admin_tok, s1_id, sample_name="SecretLab-1", env={}
            )
        conn.rollback()
        with pytest.raises(KeyProviderSecurityError):
            write_sample_restricted_fields(
                conn,
                admin_tok,
                s1_id,
                sample_name="SecretLab-1",
                env={"GOLIATH_ENV": "production", "GOLIATH_KEY_PROVIDER": "local"},
            )
        conn.rollback()

        # 4. Authorized G1 encrypt/decrypt round-trip + unauthorized read redaction.
        meta_obj_id = write_sample_restricted_fields(
            conn,
            admin_tok,
            s1_id,
            sample_name=f"LAB-{tag}",
            age=52,
            height=175,
            weight=74,
            extras={"collection_note": "synthetic-note"},
            key_provider=kp,
        )
        conn.commit()

        # Raw ObjValues must hold $goliath_enc=v1 envelopes only, and Label = SampleCode.
        with conn.cursor() as cur:
            cur.execute(
                'SELECT "Data" FROM "Meta"."ObjValues" '
                'WHERE "ObjID" = %s '
                '  AND "ClassID" = (SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = \'omics/Sample\')',
                (meta_obj_id,),
            )
            raw_doc = cur.fetchone()[0]
            assert raw_doc["sample_code"] == s1_code
            for fld in SAMPLE_RESTRICTED_FIELDS:
                assert is_encrypted_envelope(raw_doc[fld])

        # Authorized reader decrypts plaintext.
        dec = read_sample_meta_decrypted(conn, admin_tok, meta_obj_id, key_provider=kp)["document"]
        assert dec["sample_name"] == f"LAB-{tag}"
        assert dec["age"] == 52
        assert dec["height"] == 175
        assert dec["weight"] == 74
        assert dec["extras"] == {"collection_note": "synthetic-note"}

        # Unauthorized reader gets [REDACTED] without touching KEK.
        redacted = read_sample_meta_decrypted(
            conn, reader_tok, meta_obj_id, key_provider=_SpyRefusingKeyProvider()
        )["document"]
        for fld in SAMPLE_RESTRICTED_FIELDS:
            assert redacted[fld] == REDACTED_PLACEHOLDER

        # 5. sp_meta_mirror_sample preserves all 5 ciphertext envelopes and uses SampleCode as Label.
        with conn.cursor() as cur:
            cur.execute('UPDATE portal."Samples" SET "Stage" = %s WHERE "ID" = %s', ("III", s1_id))
            cur.execute("SELECT omics_clinical.sp_meta_mirror_sample(%s)", (s1_id,))
        conn.commit()

        dec_after_mirror = read_sample_meta_decrypted(
            conn, admin_tok, meta_obj_id, key_provider=kp
        )["document"]
        assert dec_after_mirror["sample_name"] == f"LAB-{tag}"
        assert dec_after_mirror["age"] == 52
        assert dec_after_mirror["height"] == 175
        assert dec_after_mirror["weight"] == 74
        assert dec_after_mirror["extras"] == {"collection_note": "synthetic-note"}
        assert dec_after_mirror["stage"] == "III"
        assert dec_after_mirror["Label"] == s1_code

        # 6. Masked semantic list returns sample_code and NULL for sample_name / age.
        with conn.cursor() as cur:
            cur.execute(
                "SELECT sample_code, sample_name, age, stage "
                "FROM omics_clinical.fn_semantic_sample_list(%s, %s::jsonb, 10)",
                (admin_uid, json.dumps({"sample_code": s1_code})),
            )
            listed = cur.fetchall()
            assert listed == [(s1_code, None, None, "III")]

            # 7. record_history excludes SampleName, Age, Height, Weight, Extras.
            cur.execute(
                "SELECT before_doc, after_doc FROM omics_clinical.record_history "
                "WHERE table_name = 'portal.Samples' AND row_key = jsonb_build_object('ID', %s)",
                (s1_id,),
            )
            for b_doc, a_doc in cur.fetchall():
                for doc in (b_doc, a_doc):
                    if doc is None:
                        continue
                    for col in ("SampleName", "Age", "Height", "Weight", "Extras"):
                        assert col not in doc


def test_pg_sample_migration_duplicate_consolidation_and_gated_drop_script(
    pg_sample_env: dict[str, str],
    tmp_path: Path,
) -> None:
    tag = _safe_tag()
    scope_id = _create_scope(pg_sample_env, tag)
    admin_uid, admin_tok = _create_session(
        pg_sample_env,
        tag=f"M{tag}",
        scope_id=scope_id,
        permissions=[
            "platform.security.admin",
            "meta.object.read",
            "meta.object.write",
            "meta.schema.read",
            "meta.restricted.read",
        ],
        role_prefix="smp_mig",
    )
    pat_id = _create_institution_and_patient(pg_sample_env, tag, admin_uid)
    kp = _make_local_key_provider(tmp_path / "kek_mig.json")

    legacy_name = f"LEGACY-LAB-{tag}"
    # Plant a pre-PR-C Sample row with plaintext restricted columns.
    s_id = int(
        _psql(
            f"""
            DO $$
            BEGIN
              ALTER TABLE portal."Samples" DISABLE TRIGGER trg_samples_forbid_plaintext_restricted;
              INSERT INTO portal."Samples" ("PatientID", "SampleName", "Age", "Height", "Weight", "Extras")
              VALUES ({pat_id}, {_sql_lit(legacy_name)}, 61, 168, 66, '{{"legacy_note":"synthetic"}}'::jsonb);
              ALTER TABLE portal."Samples" ENABLE TRIGGER trg_samples_forbid_plaintext_restricted;
            END $$;
            SELECT "ID" FROM portal."Samples" WHERE "PatientID" = {pat_id} AND "SampleName" = {_sql_lit(legacy_name)};
            """,
            pg_sample_env,
        )
    )
    s_code = _psql(f'SELECT "SampleCode" FROM portal."Samples" WHERE "ID" = {s_id}', pg_sample_env)
    assert s_code.startswith("SMP-")

    # Plant a legacy omics/SequencingRun Meta object still holding duplicate sample_name.
    run_obj_id = int(
        _psql(
            f"""
            DO $$
            DECLARE
              v_cls integer;
              v_obj integer;
            BEGIN
              SELECT "ID" INTO v_cls FROM "Meta"."Classes" WHERE "Name" = 'omics/SequencingRun';
              ALTER TABLE "Meta"."ObjValues" DISABLE TRIGGER trg_meta_objvalues_restricted_ciphertext;
              v_obj := "Meta".sp_obj_insert(
                v_cls,
                jsonb_build_object(
                  'Label', 'RUN-LEGACY-{tag}',
                  'source_node_execution_id', 990001,
                  'workflow_instance_id', 990001,
                  'sample_name', {_sql_lit(legacy_name)},
                  'sample_id', {s_id},
                  'fastq_count', 2
                )
              );
              ALTER TABLE "Meta"."ObjValues" ENABLE TRIGGER trg_meta_objvalues_restricted_ciphertext;
            END $$;
            SELECT v."ObjID"
            FROM "Meta"."ObjValues" v
            JOIN "Meta"."Classes" c ON c."ID" = v."ClassID"
            WHERE c."Name" = 'omics/SequencingRun' AND v."Data"->>'sample_name' = {_sql_lit(legacy_name)}
            ORDER BY v."ObjID" DESC LIMIT 1;
            """,
            pg_sample_env,
        )
    )

    try:
        # 1. Dry-run reports plaintext + duplicate counts without modifying rows.
        with _connect(pg_sample_env) as conn:
            dry = migrate_sample_restricted_fields(conn, admin_tok, apply=False)
            conn.rollback()
        assert dry.mode == "dry-run"
        assert dry.samples_with_plaintext_before >= 1
        assert dry.duplicate_run_sample_name_before >= 1
        assert dry.samples_migrated == 0

        # 2. Apply encrypts Sample restricted fields, NULLs retired SQL cols, consolidates duplicate run sample_name.
        with _connect(pg_sample_env) as conn:
            applied = migrate_sample_restricted_fields(
                conn, admin_tok, apply=True, key_provider=kp
            )
            conn.commit()
        assert applied.mode == "apply"
        assert applied.samples_with_plaintext_after == 0
        assert applied.live_meta_unencrypted_after == 0
        assert applied.duplicate_run_sample_name_after == 0
        assert applied.duplicate_runs_consolidated >= 1
        assert applied.ledger_verify_failures == 0

        # Verify SequencingRun object now has sample_code and null sample_name.
        with _connect(pg_sample_env) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    'SELECT "Data" FROM "Meta"."ObjValues" '
                    'WHERE "ObjID" = %s '
                    '  AND "ClassID" = (SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = \'omics/SequencingRun\')',
                    (run_obj_id,),
                )
                run_doc = cur.fetchone()[0]
                assert run_doc["sample_code"] == s_code
                assert run_doc.get("sample_name") is None

            # Verify Sample Meta decrypts migrated values.
            meta_obj_id = int(
                _psql(f'SELECT "MetaObjectID" FROM portal."Samples" WHERE "ID" = {s_id}', pg_sample_env)
            )
            dec = read_sample_meta_decrypted(conn, admin_tok, meta_obj_id, key_provider=kp)["document"]
            assert dec["sample_name"] == legacy_name
            assert dec["age"] == 61
            assert dec["height"] == 168
            assert dec["weight"] == 66
            assert dec["extras"] == {"legacy_note": "synthetic"}

            # 3. Idempotent re-run is a no-op.
            second = migrate_sample_restricted_fields(
                conn, admin_tok, apply=True, key_provider=kp
            )
            conn.commit()
            assert second.samples_migrated == 0
            assert second.duplicate_runs_consolidated == 0

        # 4. Gated drop script: dry-run reports deprecated field; --apply without owner flags fails closed.
        drop_mod = _load_drop_script()
        with _connect(pg_sample_env) as conn:
            drop_dry = drop_mod.inspect_or_drop_deprecated_sample_name_duplicates(conn, apply=False)
            conn.rollback()
            assert drop_dry["mode"] == "dry-run"
            assert drop_dry["owner_approval_required"] is True
            assert drop_dry["dropped_fields"] == []
            assert all(d["deprecated_field_exists"] for d in drop_dry["deprecated_duplicates"])

            with pytest.raises(RuntimeError, match="owner approval"):
                drop_mod.inspect_or_drop_deprecated_sample_name_duplicates(
                    conn, apply=True, owner_approved=False, confirmed=False
                )
            conn.rollback()
    finally:
        # Ensure no unmigrated plaintext remains in shared test DB if a step fails.
        _psql(
            f'UPDATE portal."Samples" '
            f'SET "SampleName" = NULL, "Age" = NULL, "Height" = NULL, "Weight" = NULL, "Extras" = NULL '
            f'WHERE "ID" = {s_id}',
            pg_sample_env,
        )
