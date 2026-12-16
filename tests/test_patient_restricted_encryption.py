"""Tests for PR-A: G1 source encryption of Patient restricted fields (`external_id`, `year_born`),
non-restricted `public_individual_id`, fail-closed writes, unauthorized read redaction,
ciphertext preservation during Meta mirroring, idempotent migration, and ENA importer.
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

from goliath_app.security.envelope import (
    REDACTED_PLACEHOLDER,
    SHREDDED_PLACEHOLDER,
    is_encrypted_envelope,
)
from goliath_app.security.key_providers import (
    KeyProvider,
    KeyProviderSecurityError,
    LocalKeyProvider,
    WrappedKeyResult,
)
from goliath_omics.security.migration import migrate_patient_restricted_fields
from goliath_omics.security.restricted_writes import (
    read_patient_meta_decrypted,
    write_patient_restricted_fields,
)
from goliath_omics.seed.meta_classes import (
    CLINICAL_FIELD_SENSITIVITY,
    META_CLASS_SPECS,
)
from goliath_omics.semantic.catalog import PATIENT_ENTITY
from goliath_omics.semantic.models import PatientRow
from methyl_domain.coded_ids import CodedIdValidationError, validate_public_individual_id

REPO_ROOT = Path(__file__).resolve().parents[1]


def _safe_tag() -> str:
    """Letter-rich unique tag that cannot match O22 6-digit MRN patterns."""
    return f"R{uuid.uuid4().hex[:3]}X{uuid.uuid4().hex[:3]}".upper()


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
    """Test double that fails if unauthorized read path attempts any unwrap/wrap."""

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


def _load_ena_importer() -> Any:
    path = REPO_ROOT / "scripts" / "import_ena_public_samples.py"
    spec = importlib.util.spec_from_file_location("import_ena_public_samples_pg", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Pure-Python unit tests (Meta / semantic definitions & public_individual_id)
# ---------------------------------------------------------------------------
def test_patient_meta_and_semantic_definitions_separate_public_and_restricted_ids() -> None:
    patient_cls = next(c for c in META_CLASS_SPECS if c["class_name"] == "omics/Patient")
    field_names = {f["name"] for f in patient_cls["fields"]}
    assert "external_id" in field_names
    assert "year_born" in field_names
    assert "public_individual_id" in field_names

    assert CLINICAL_FIELD_SENSITIVITY[("omics/Patient", "external_id")] == "restricted"
    assert CLINICAL_FIELD_SENSITIVITY[("omics/Patient", "year_born")] == "restricted"
    assert ("omics/Patient", "public_individual_id") not in CLINICAL_FIELD_SENSITIVITY

    attrs = {a.code: a for a in PATIENT_ENTITY.attributes}
    assert attrs["external_id"].sensitivity == "restricted"
    assert attrs["year_born"].sensitivity == "restricted"
    assert attrs["public_individual_id"].sensitivity == "none"
    assert attrs["public_individual_id"].role == "list"

    row_fields = list(PatientRow.model_fields.keys())
    assert row_fields[-1] == "public_individual_id"
    assert row_fields[-2] == "meta_object_id"


def test_validate_public_individual_id_accepts_archive_ids_and_rejects_phi() -> None:
    assert validate_public_individual_id("HG00621") == "HG00621"
    assert validate_public_individual_id("NA12878") == "NA12878"
    assert validate_public_individual_id("SAMN40381571") == "SAMN40381571"
    assert validate_public_individual_id(None) is None
    assert validate_public_individual_id("") is None

    for bad in ("Jane Doe", "123-45-6789", "user@example.org", "1985-04-12", "555-867-5309"):
        with pytest.raises(CodedIdValidationError):
            validate_public_individual_id(bad)


# ---------------------------------------------------------------------------
# PostgreSQL integration tests
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def pg_g1_env() -> dict[str, str]:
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
    role_prefix: str = "role",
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
    role_name = f"{role_prefix}_{tag.lower()}"
    role_id = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Roles" ("Name", "BypassScope")
            VALUES ({_sql_lit(role_name)}, false)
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
    return uid, tok


def _create_admin_and_reader_sessions(
    env: dict[str, str],
    *,
    tag: str,
    scope_id: int,
) -> tuple[tuple[int, str], tuple[int, str]]:
    admin = _create_session(
        env,
        tag=f"A{tag}",
        scope_id=scope_id,
        permissions=[
            "platform.security.admin",
            "meta.object.write",
            "meta.object.read",
            "meta.schema.read",
            "meta.restricted.read",
        ],
        role_prefix="g1_admin",
    )
    reader_no_restricted = _create_session(
        env,
        tag=f"U{tag}",
        scope_id=scope_id,
        permissions=[
            "meta.object.read",
            "meta.schema.read",
        ],
        role_prefix="g1_reader",
    )
    return admin, reader_no_restricted


def test_pg_encrypt_decrypt_unauthorized_redaction_and_mirror_preservation(
    pg_g1_env: dict[str, str],
    tmp_path: Path,
) -> None:
    env = pg_g1_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    (admin_uid, admin_tok), (_reader_uid, reader_tok) = _create_admin_and_reader_sessions(
        env, tag=tag, scope_id=scope_id
    )
    provider = _make_local_key_provider(tmp_path / "local-kek.json")

    inst_id = int(
        _psql(
            f"""INSERT INTO portal."Institutions" ("Name") VALUES ({_sql_lit('INST-' + tag)}) RETURNING "ID" """,
            env,
        )
    )
    _psql(
        f"""
        SELECT omics_clinical.sp_institution_code_attest(
          {inst_id}, {admin_uid}, 'v1', true, true, true, now() + interval '180 days', {_sql_lit('a' * 64)}
        )
        """,
        env,
    )
    patient_code = f"PT-{tag}"
    pub_id = f"HG{(int(uuid.uuid4().hex[:5], 16) % 90000) + 10000}"
    secret_ext = f"SECEXT-{tag}"
    secret_year = 1978

    # Create patient with non-restricted public_individual_id via semantic procedure.
    created = _psql(
        f"""
        SELECT (r).patient_id, (r).public_individual_id, COALESCE((r).external_id, ''), COALESCE((r).year_born::text, '')
        FROM (
          SELECT omics_clinical.fn_semantic_patient_create(
            {admin_uid},
            jsonb_build_object(
              'name', {_sql_lit(patient_code)},
              'institution_id', {inst_id},
              'sex', 'F',
              'public_individual_id', {_sql_lit(pub_id)}
            )
          ) AS r
        ) q
        """,
        env,
    )
    pat_id_str, got_pub, got_ext, got_yr = created.split("|")
    pat_id = int(pat_id_str)
    assert got_pub == pub_id
    assert got_ext == ""
    assert got_yr == ""

    with _connect(env) as conn:
        meta_obj_id = write_patient_restricted_fields(
            conn,
            admin_tok,
            pat_id,
            external_id=secret_ext,
            year_born=secret_year,
            key_provider=provider,
        )
        conn.commit()

        # Source table columns remain NULL; raw ObjValues stores $goliath_enc=v1 envelopes only.
        src_row = _psql(
            f'SELECT COALESCE("ExternalID", \'\'), COALESCE("YearBorn"::text, \'\'), "PublicIndividualID" '
            f'FROM portal."Patients" WHERE "ID" = {pat_id}',
            env,
        )
        assert src_row == f"||{pub_id}"

        raw_data_str = _psql(
            f'SELECT "Data"::text FROM "Meta"."ObjValues" WHERE "ObjID" = {meta_obj_id} '
            f'AND "ClassID" = (SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = \'omics/Patient\')',
            env,
        )
        assert secret_ext not in raw_data_str
        assert str(secret_year) not in raw_data_str
        raw_doc = json.loads(raw_data_str)
        assert is_encrypted_envelope(raw_doc["external_id"])
        assert is_encrypted_envelope(raw_doc["year_born"])
        assert raw_doc["public_individual_id"] == pub_id

        # DEK registered under subject_ref = patient_code so O19 erasure can shred it.
        dk_id = str(raw_doc["external_id"]["data_key_id"])
        subj_ref = _psql(
            f"SELECT subject_ref FROM portal.data_key WHERE data_key_id = {_sql_lit(dk_id)}",
            env,
        )
        assert subj_ref == patient_code

        # Authorized reader gets exact plaintext through GoliathApp's sanctioned decrypt path.
        auth_can = _psql(
            f"SELECT portal.sp_session_can_decrypt_restricted({_sql_lit(admin_tok)}, {meta_obj_id})",
            env,
        )
        assert auth_can == "t"
        auth_res = read_patient_meta_decrypted(conn, admin_tok, pat_id, key_provider=provider)
        assert auth_res["document"]["external_id"] == secret_ext
        assert auth_res["document"]["year_born"] == secret_year
        assert auth_res["document"]["public_individual_id"] == pub_id

        # Unauthorized reader (has meta.object.read but NOT meta.restricted.read) gets [REDACTED]
        # without ever touching key material!
        unauth_can = _psql(
            f"SELECT portal.sp_session_can_decrypt_restricted({_sql_lit(reader_tok)}, {meta_obj_id})",
            env,
        )
        assert unauth_can == "f"
        unauth_res = read_patient_meta_decrypted(
            conn, reader_tok, pat_id, key_provider=_SpyRefusingKeyProvider()
        )
        assert unauth_res["document"]["external_id"] == REDACTED_PLACEHOLDER
        assert unauth_res["document"]["year_born"] == REDACTED_PLACEHOLDER
        assert unauth_res["document"]["public_individual_id"] == pub_id

        # Partial update of external_id preserves existing encrypted year_born and public_individual_id.
        new_ext = f"SECEXT2-{tag}"
        write_patient_restricted_fields(
            conn,
            admin_tok,
            pat_id,
            external_id=new_ext,
            key_provider=provider,
        )
        conn.commit()
        after_partial = read_patient_meta_decrypted(conn, admin_tok, pat_id, key_provider=provider)
        assert after_partial["document"]["external_id"] == new_ext
        assert after_partial["document"]["year_born"] == secret_year
        assert after_partial["document"]["public_individual_id"] == pub_id

        # Semantic non-restricted update + sp_meta_mirror_patient preserves G1 ciphertexts!
        _psql(
            f"""
            SELECT (r).patient_id
            FROM (
              SELECT omics_clinical.fn_semantic_patient_update(
                {admin_uid},
                jsonb_build_object('patient_id', {pat_id}, 'sex', 'M')
              ) AS r
            ) q
            """,
            env,
        )
        _psql(f"SELECT omics_clinical.sp_meta_mirror_patient({pat_id})", env)
        after_mirror = read_patient_meta_decrypted(conn, admin_tok, pat_id, key_provider=provider)
        assert after_mirror["document"]["sex"] == "M"
        assert after_mirror["document"]["external_id"] == new_ext
        assert after_mirror["document"]["year_born"] == secret_year
        assert after_mirror["document"]["public_individual_id"] == pub_id

        # Semantic list & v_patient expose public_individual_id and always mask restricted fields to NULL.
        list_row = _psql(
            f"""
            SELECT patient_id, public_individual_id, COALESCE(external_id, ''), COALESCE(year_born::text, '')
            FROM omics_clinical.fn_semantic_patient_list(
              {admin_uid},
              jsonb_build_object('public_individual_id', {_sql_lit(pub_id)}),
              10
            )
            """,
            env,
        )
        assert list_row == f"{pat_id}|{pub_id}||"

        # O19 shred destroys subject DEKs -> authorized reader receives [SHREDDED].
        _psql(
            f"SELECT * FROM portal.sp_session_shred_subject({_sql_lit(admin_tok)}, {_sql_lit(patient_code)}, NULL, 'g1_test_shred')",
            env,
        )
        after_shred = read_patient_meta_decrypted(conn, admin_tok, pat_id, key_provider=provider)
        assert after_shred["document"]["external_id"] == SHREDDED_PLACEHOLDER
        assert after_shred["document"]["year_born"] == SHREDDED_PLACEHOLDER


def test_pg_fail_closed_writers_sql_procedures_and_missing_or_prohibited_kek(
    pg_g1_env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = pg_g1_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    (admin_uid, admin_tok), _ = _create_admin_and_reader_sessions(env, tag=tag, scope_id=scope_id)

    inst_id = int(
        _psql(
            f"""INSERT INTO portal."Institutions" ("Name") VALUES ({_sql_lit('FC-INST-' + tag)}) RETURNING "ID" """,
            env,
        )
    )
    _psql(
        f"""
        SELECT omics_clinical.sp_institution_code_attest(
          {inst_id}, {admin_uid}, 'v1', true, true, true, now() + interval '180 days', {_sql_lit('b' * 64)}
        )
        """,
        env,
    )

    # 1. Direct SQL INSERT with plaintext ExternalID or YearBorn fails closed.
    with pytest.raises(RuntimeError, match="restricted_plaintext_forbidden"):
        _psql(
            f"""INSERT INTO portal."Patients" ("Name", "InstitutionID", "ExternalID")
                VALUES ({_sql_lit('FC1-' + tag)}, {inst_id}, 'PLAINTEXT-EXT')""",
            env,
        )
    with pytest.raises(RuntimeError, match="restricted_plaintext_forbidden"):
        _psql(
            f"""INSERT INTO portal."Patients" ("Name", "InstitutionID", "YearBorn")
                VALUES ({_sql_lit('FC2-' + tag)}, {inst_id}, 1984)""",
            env,
        )

    # 2. Semantic create/update with plaintext external_id or year_born fails closed.
    with pytest.raises(RuntimeError, match="restricted_field_requires_g1_encryption"):
        _psql(
            f"""SELECT omics_clinical.fn_semantic_patient_create(
                  {admin_uid},
                  jsonb_build_object('name', {_sql_lit('FC3-' + tag)}, 'institution_id', {inst_id}, 'external_id', 'PLAINTEXT-EXT')
                )""",
            env,
        )
    with pytest.raises(RuntimeError, match="restricted_field_requires_g1_encryption"):
        _psql(
            f"""SELECT omics_clinical.fn_semantic_patient_create(
                  {admin_uid},
                  jsonb_build_object('name', {_sql_lit('FC4-' + tag)}, 'institution_id', {inst_id}, 'year_born', 1984)
                )""",
            env,
        )

    # Create valid patient without restricted fields, then verify UPDATE paths fail closed.
    pat_id = int(
        _psql(
            f"""INSERT INTO portal."Patients" ("Name", "InstitutionID")
                VALUES ({_sql_lit('FC5-' + tag)}, {inst_id}) RETURNING "ID" """,
            env,
        )
    )
    with pytest.raises(RuntimeError, match="restricted_plaintext_forbidden"):
        _psql(
            f"""UPDATE portal."Patients" SET "ExternalID" = 'PLAINTEXT-UPD' WHERE "ID" = {pat_id}""",
            env,
        )
    with pytest.raises(RuntimeError, match="restricted_plaintext_forbidden"):
        _psql(
            f"""UPDATE portal."Patients" SET "YearBorn" = 1984 WHERE "ID" = {pat_id}""",
            env,
        )
    with pytest.raises(RuntimeError, match="restricted_field_requires_g1_encryption"):
        _psql(
            f"""SELECT omics_clinical.fn_semantic_patient_update(
                  {admin_uid},
                  jsonb_build_object('patient_id', {pat_id}, 'external_id', 'PLAINTEXT-UPD')
                )""",
            env,
        )
    with pytest.raises(RuntimeError, match="restricted_field_requires_g1_encryption"):
        _psql(
            f"""SELECT omics_clinical.fn_semantic_patient_update(
                  {admin_uid},
                  jsonb_build_object('patient_id', {pat_id}, 'year_born', 1984)
                )""",
            env,
        )

    # 3. Python writer fails closed when no KeyProvider / KEK is configured.
    with _connect(env) as conn:
        with pytest.raises(KeyProviderSecurityError):
            write_patient_restricted_fields(
                conn,
                admin_tok,
                pat_id,
                external_id=f"EXT-{tag}",
                env={},
            )
        conn.rollback()

        # 4. Python writer fails closed when local KEK is attempted in production (G8).
        kek_file = tmp_path / "prod-forbidden-kek.json"
        _make_local_key_provider(kek_file)
        monkeypatch.setenv("GOLIATH_ENV", "production")
        with pytest.raises(KeyProviderSecurityError):
            write_patient_restricted_fields(
                conn,
                admin_tok,
                pat_id,
                external_id=f"EXT-{tag}",
                env={
                    "GOLIATH_KEY_PROVIDER": "local",
                    "GOLIATH_LOCAL_KEK_FILE": str(kek_file),
                },
            )
        conn.rollback()

    # Confirm zero plaintext leaked into portal.Patients.
    assert (
        _psql(
            f'SELECT COALESCE("ExternalID", \'\') || \'|\' || COALESCE("YearBorn"::text, \'\') '
            f'FROM portal."Patients" WHERE "ID" = {pat_id}',
            env,
        )
        == "|"
    )


def test_pg_idempotent_migration_converts_legacy_plaintext_and_preserves_history(
    pg_g1_env: dict[str, str],
    tmp_path: Path,
) -> None:
    env = pg_g1_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    (_admin_uid, admin_tok), (_reader_uid, reader_tok) = _create_admin_and_reader_sessions(
        env, tag=tag, scope_id=scope_id
    )
    provider = _make_local_key_provider(tmp_path / "migration-kek.json")

    inst_id = int(
        _psql(
            f"""INSERT INTO portal."Institutions" ("Name") VALUES ({_sql_lit('MIG-INST-' + tag)}) RETURNING "ID" """,
            env,
        )
    )
    legacy_code_1 = f"MIG1-{tag}"
    legacy_ext_1 = f"LEGEXT1-{tag}"
    legacy_year_1 = 1974
    legacy_code_2 = f"MIG2-{tag}"
    legacy_ext_2 = f"LEGEXT2-{tag}"

    # Plant pre-PR-A legacy state simulating production before triggers existed,
    # then immediately re-enable triggers inside the same session block.
    planted = _psql(
        f"""
        DO $$
        DECLARE
          v_p1 int;
          v_p2 int;
          v_m2 int;
          v_cls int;
        BEGIN
          SELECT "ID" INTO v_cls FROM "Meta"."Classes" WHERE "Name" = 'omics/Patient';
          ALTER TABLE portal."Patients" DISABLE TRIGGER trg_patients_forbid_plaintext_restricted;
          INSERT INTO portal."Patients" ("Name", "InstitutionID", "Sex", "ExternalID", "YearBorn")
          VALUES ({_sql_lit(legacy_code_1)}, {inst_id}, 'M', {_sql_lit(legacy_ext_1)}, {legacy_year_1})
          RETURNING "ID" INTO v_p1;

          INSERT INTO portal."Patients" ("Name", "InstitutionID", "Sex")
          VALUES ({_sql_lit(legacy_code_2)}, {inst_id}, 'F')
          RETURNING "ID" INTO v_p2;
          ALTER TABLE portal."Patients" ENABLE TRIGGER trg_patients_forbid_plaintext_restricted;

          -- Plant a legacy record_history row containing plaintext ExternalID/YearBorn (must NOT be scrubbed by PR-A).
          INSERT INTO omics_clinical.record_history (table_name, row_key, op, after_doc)
          VALUES (
            'portal.Patients',
            jsonb_build_object('ID', v_p1),
            'insert',
            jsonb_build_object('ID', v_p1, 'Name', {_sql_lit(legacy_code_1)}, 'ExternalID', {_sql_lit(legacy_ext_1)}, 'YearBorn', {legacy_year_1})
          );

          -- Plant a legacy unencrypted live Meta.ObjValues row + ObjValuesHistory row for patient 2.
          v_m2 := omics_clinical.sp_meta_mirror_patient(v_p2);
          INSERT INTO portal."ScopedMetaObjects" ("ObjID", "ScopeID")
          VALUES (v_m2, {scope_id}) ON CONFLICT DO NOTHING;

          ALTER TABLE "Meta"."ObjValues" DISABLE TRIGGER trg_meta_objvalues_restricted_ciphertext;
          UPDATE "Meta"."ObjValues"
          SET "Data" = "Data" || jsonb_build_object('external_id', {_sql_lit(legacy_ext_2)})
          WHERE "ObjID" = v_m2 AND "ClassID" = v_cls;
          ALTER TABLE "Meta"."ObjValues" ENABLE TRIGGER trg_meta_objvalues_restricted_ciphertext;
        END $$;
        SELECT
          (SELECT "ID" FROM portal."Patients" WHERE "Name" = {_sql_lit(legacy_code_1)}),
          (SELECT "ID" FROM portal."Patients" WHERE "Name" = {_sql_lit(legacy_code_2)});
        """,
        env,
    )
    p1_id, p2_id = [int(x) for x in planted.split("|")]

    with _connect(env) as conn:
        # 1. Dry-run reports counts without modifying rows.
        dry = migrate_patient_restricted_fields(conn, admin_tok, apply=False)
        conn.rollback()
        assert dry.mode == "dry-run"
        assert dry.patients_with_plaintext_before >= 1
        assert dry.live_meta_unencrypted_before >= 1
        assert dry.patients_migrated == 0
        assert dry.live_meta_rows_migrated == 0
        assert dry.remaining_record_history_plaintext_rows >= 1
        assert dry.remaining_meta_history_plaintext_rows >= 1

        # 2. Apply without KEK fails closed and leaves plaintext untouched.
        with pytest.raises(KeyProviderSecurityError):
            migrate_patient_restricted_fields(conn, admin_tok, apply=True, env={})
        conn.rollback()

        # 3. Apply with valid KeyProvider migrates both sources cleanly.
        applied = migrate_patient_restricted_fields(
            conn, admin_tok, apply=True, key_provider=provider
        )
        conn.commit()
        assert applied.mode == "apply"
        assert p1_id in applied.migrated_patient_ids
        assert applied.patients_migrated >= 1
        assert applied.live_meta_rows_migrated >= 1
        assert applied.patients_with_plaintext_after == 0
        assert applied.live_meta_unencrypted_after == 0
        assert applied.ledger_verify_failures == 0
        # History rows were NOT deleted or scrubbed by PR-A!
        assert applied.remaining_record_history_plaintext_rows >= 1
        assert applied.remaining_meta_history_plaintext_rows >= 1

        # Authorized reader decrypts exact migrated values; unauthorized reader sees [REDACTED].
        p1_auth = read_patient_meta_decrypted(conn, admin_tok, p1_id, key_provider=provider)
        assert p1_auth["document"]["external_id"] == legacy_ext_1
        assert p1_auth["document"]["year_born"] == legacy_year_1

        p1_unauth = read_patient_meta_decrypted(
            conn, reader_tok, p1_id, key_provider=_SpyRefusingKeyProvider()
        )
        assert p1_unauth["document"]["external_id"] == REDACTED_PLACEHOLDER
        assert p1_unauth["document"]["year_born"] == REDACTED_PLACEHOLDER

        p2_auth = read_patient_meta_decrypted(conn, admin_tok, p2_id, key_provider=provider)
        assert p2_auth["document"]["external_id"] == legacy_ext_2

        # 4. Re-running migration is idempotent (0 rows migrated, ciphertexts intact).
        second = migrate_patient_restricted_fields(
            conn, admin_tok, apply=True, key_provider=provider
        )
        conn.commit()
        assert second.patients_with_plaintext_before == 0
        assert second.live_meta_unencrypted_before == 0
        assert second.patients_migrated == 0
        assert second.live_meta_rows_migrated == 0
        assert second.ledger_verify_failures == 0

        p1_after_rerun = read_patient_meta_decrypted(conn, admin_tok, p1_id, key_provider=provider)
        assert p1_after_rerun["document"]["external_id"] == legacy_ext_1
        assert p1_after_rerun["document"]["year_born"] == legacy_year_1


def test_pg_ena_importer_updates_existing_patient_to_public_individual_id(
    pg_g1_env: dict[str, str],
) -> None:
    env = pg_g1_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    (admin_uid, _admin_tok), _ = _create_admin_and_reader_sessions(env, tag=tag, scope_id=scope_id)

    importer = _load_ena_importer()
    inst_name = f"ENA-T-{tag}"
    pub_id = f"HG{(int(uuid.uuid4().hex[:5], 16) % 90000) + 10000}"

    with _connect(env) as conn:
        with conn.cursor() as cur:
            inst_id, inst_status = importer.upsert_institution(cur, admin_uid, inst_name)
            assert inst_status == "created"
            cur.execute(
                """
                SELECT omics_clinical.sp_institution_code_attest(
                  %s::integer, %s::integer, 'v1', true, true, true, now() + interval '180 days', %s
                )
                """,
                (inst_id, admin_uid, "c" * 64),
            )

            # Seed pre-existing patient matching (InstitutionID, Name) with PublicIndividualID NULL.
            cur.execute(
                'INSERT INTO portal."Patients" ("Name", "InstitutionID", "Sex") '
                'VALUES (%s, %s, %s) RETURNING "ID"',
                (pub_id, inst_id, "M"),
            )
            existing_row = cur.fetchone()
            assert existing_row is not None
            existing_pid = int(existing_row[0])

            # Importer updates existing patient in place with public_individual_id (no duplicate).
            pid, status = importer.upsert_patient(
                cur,
                admin_uid,
                inst_id,
                {
                    "name": pub_id,
                    "public_individual_id": pub_id,
                    "external_id": None,
                    "year_born": None,
                    "sex": "M",
                    "race": None,
                    "ethnicity": None,
                },
            )
            assert pid == existing_pid
            assert status == "updated"

            # Second call matches by PublicIndividualID and stays idempotent.
            pid2, status2 = importer.upsert_patient(
                cur,
                admin_uid,
                inst_id,
                {
                    "name": pub_id,
                    "public_individual_id": pub_id,
                    "external_id": None,
                    "year_born": None,
                    "sex": "M",
                    "race": None,
                    "ethnicity": None,
                },
            )
            assert pid2 == existing_pid
            assert status2 == "updated"
        conn.commit()

    row = _psql(
        f'SELECT "PublicIndividualID", COALESCE("ExternalID", \'\'), COALESCE("YearBorn"::text, \'\') '
        f'FROM portal."Patients" WHERE "ID" = {existing_pid}',
        env,
    )
    assert row == f"{pub_id}||"
