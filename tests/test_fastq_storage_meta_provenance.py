"""Live PostgreSQL integration test for PR-D: omics/StoredObject Meta key-ref provenance & read audit."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path
from shutil import which

import psycopg
import pytest
from goliath_omics.security.storage_object_meta import (
    read_stored_object_meta_authorized,
    register_encrypted_stored_object_meta,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def pg_storage_meta_env() -> dict[str, str]:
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
    subprocess.run(
        [sys.executable, "-m", "goliath_omics.seed.meta_classes"],
        env={**env, "PYTHONPATH": str(REPO_ROOT / "src")},
        check=True,
        cwd=str(REPO_ROOT),
    )
    return env


def _connect(env: dict[str, str]) -> psycopg.Connection:
    return psycopg.connect(
        host=env["PGHOST"],
        port=int(env["PGPORT"]),
        user=env["PGUSER"],
        password=env["PGPASSWORD"],
        dbname=env["PGDATABASE"],
        sslmode=env.get("PGSSLMODE", "prefer"),
        sslrootcert=env.get("PGSSLROOTCERT") or None,
    )


def test_encrypted_fastq_meta_registration_and_authorized_read_audit(
    pg_storage_meta_env: dict[str, str],
) -> None:
    tag = uuid.uuid4().hex[:8].upper()
    data_key_id = str(uuid.uuid4())
    obj_uuid = str(uuid.uuid4())
    obj_key = f"STDY01/{obj_uuid}.fastq.gz"
    pt_sha = "a" * 64
    ct_sha = "b" * 64
    subject_code = f"PAT-RD{tag[:6]}"

    with _connect(pg_storage_meta_env) as conn:
        with conn.cursor() as cur:
            # Create org scope + authorized user + session via portal RBAC.
            cur.execute("SELECT * FROM portal.sp_organization_create(%s)", (f"PRD Org {tag}",))
            _org_id, scope_id = cur.fetchone()
            cur.execute(
                'INSERT INTO "RBAC"."Users" (email, "FullName", "Active") '
                "VALUES (%s, %s, 1) RETURNING \"ID\"",
                (f"prd_admin_{tag.lower()}@example.org", f"PRD Admin {tag}"),
            )
            admin_uid = int(cur.fetchone()[0])
            cur.execute(
                'INSERT INTO "RBAC"."Roles" ("Name", "BypassScope") VALUES (%s, false) RETURNING "ID"',
                (f"prd_admin_{tag.lower()}",),
            )
            role_id = int(cur.fetchone()[0])
            cur.execute(
                'INSERT INTO "RBAC"."Role_Permissions" ("RoleID", "PermissionID") '
                'SELECT %s, p."ID" FROM "RBAC"."Permissions" p '
                "WHERE p.\"Name\" IN ('meta.object.read', 'meta.object.write') "
                "ON CONFLICT DO NOTHING",
                (role_id,),
            )
            cur.execute(
                'INSERT INTO "RBAC"."UserRoleGrants" ("UserID", "RoleID", "GrantType", "ScopeID", "Active", "GrantedAtUtc") '
                "VALUES (%s, %s, 'DIRECT', %s, true, now())",
                (admin_uid, role_id, scope_id),
            )
            cur.execute("SELECT portal.sp_security_meta_refresh_cache()")
            cur.execute(
                "INSERT INTO portal.security_grant_cache "
                "(grant_obj_id, user_id, role_id, scope_id, active, revoked_at_utc, bypass_scope) "
                "VALUES (%s, %s, %s, %s, true, NULL, false) ON CONFLICT DO NOTHING",
                (-admin_uid, admin_uid, role_id, scope_id),
            )
            admin_tok = f"tok-prd-{tag}-{uuid.uuid4().hex}"
            cur.execute(
                'INSERT INTO "RBAC"."Sessions" ("UserID", "Created", "ActiveScopeID", "AuthenticatedAtUtc", "MfaVerified") '
                "VALUES (%s, now(), %s, now(), true) RETURNING \"ID\"",
                (admin_uid, scope_id),
            )
            sess_id = int(cur.fetchone()[0])
            cur.execute(
                'INSERT INTO "RBAC"."Session_Roles" ("SessionID", "RoleID") VALUES (%s, %s)',
                (sess_id, role_id),
            )
            cur.execute(
                'INSERT INTO "RBAC"."SessionTokens" ("SessionID", "TokenHash", "ExpiresAtUtc", "LastRefreshedAtUtc") '
                "VALUES (%s, wf.wf_sha256_text(%s), now() + interval '8 hours', now())",
                (sess_id, admin_tok),
            )

            # Register a BAA-signed storage vendor and Tier-1/2 location.
            cur.execute(
                """
                SELECT omics_clinical.sp_storage_vendor_upsert(
                  %s, %s, 'signed', now(), %s, ''
                )
                """,
                (f"prd-vendor-{tag}", f"PRD Vendor {tag}", "c" * 64),
            )
            vendor_id = int(cur.fetchone()[0])
            cur.execute(
                """
                SELECT omics_clinical.sp_storage_location_upsert(
                  %s, %s, %s, 's3_compatible', 1::smallint,
                  'https://storage.example.org/prd', 'prd', 'us-east-1',
                  NULL, NULL, NULL, true, true, true, now(), 'ACTIVE'
                )
                """,
                (f"prd-loc-{tag}", f"PRD Bucket {tag}", vendor_id),
            )
            location_id = int(cur.fetchone()[0])

        # Refuses missing data_key_id / ciphertext_sha256.
        with pytest.raises(ValueError, match="data_key_id"):
            register_encrypted_stored_object_meta(
                conn,
                location_id=location_id,
                record={
                    "object_key": obj_key,
                    "subject_code": subject_code,
                    "file_kind": "fastq",
                    "plaintext_sha256": pt_sha,
                    "ciphertext_sha256": None,
                    "data_key_id": None,
                    "size_bytes": 1024,
                },
                actor_user_id=admin_uid,
            )

        reg = register_encrypted_stored_object_meta(
            conn,
            location_id=location_id,
            record={
                "object_key": obj_key,
                "subject_code": subject_code,
                "file_kind": "fastq",
                "plaintext_sha256": pt_sha,
                "ciphertext_sha256": ct_sha,
                "data_key_id": data_key_id,
                "size_bytes": 2048,
            },
            actor_user_id=admin_uid,
        )
        # Scope the Meta object to the org so RBAC authorized reads work.
        with conn.cursor() as cur:
            cur.execute(
                'INSERT INTO portal."ScopedMetaObjects" ("ObjID", "ScopeID") VALUES (%s, %s) ON CONFLICT DO NOTHING',
                (reg.meta_obj_id, scope_id),
            )
        conn.commit()

        # Authorized read returns data_key_id + hashes and emits an access audit row.
        doc = read_stored_object_meta_authorized(conn, admin_tok, reg.meta_obj_id)
        assert doc["class_name"] == "omics/StoredObject"
        assert doc["document"]["data_key_id"] == data_key_id
        assert doc["document"]["plaintext_sha256"] == pt_sha
        assert doc["document"]["ciphertext_sha256"] == ct_sha
        assert doc["document"]["object_key"] == obj_key

        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM portal.access_audit WHERE %s = ANY(object_ids)",
                (reg.meta_obj_id,),
            )
            assert int(cur.fetchone()[0]) >= 1


def test_qnap_storage_endpoint_hardening_constraints_and_meta(pg_storage_meta_env: dict[str, str]) -> None:
    """PR-E: QNAP S3-compatible endpoint hardening via omics/StorageLocation Meta & CHECKs."""
    with _connect(pg_storage_meta_env) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT omics_clinical.sp_storage_vendor_upsert(
                    'qnap-test-vendor', 'QNAP On-Prem NAS', 'signed', now(), %s, ''
                )
                """,
                ("d" * 64,),
            )
            vendor_id = int(cur.fetchone()[0])

            cur.execute(
                """
                SELECT omics_clinical.sp_storage_location_upsert(
                    'qnap-test-phi', 'QNAP Test PHI Long-Term', %s, 's3_compatible', 1::smallint,
                    'https://qnap-test.local:9000', 'goliath-omics-raw-phi', 'us-east-1',
                    NULL, NULL, NULL, true, true, true, now(), 'ACTIVE'
                )
                """,
                (vendor_id,),
            )
            loc_id = int(cur.fetchone()[0])

            cur.execute(
                """
                SELECT omics_clinical.sp_storage_location_configure_hardening(
                    p_location_id := %s,
                    p_addressing_style := 'path',
                    p_data_classification := 'phi',
                    p_require_client_side_encryption := TRUE,
                    p_key_provider_ref := 'openbao-transit-primary',
                    p_credential_env_prefix := 'QNAP_S3',
                    p_ca_bundle_env_var := 'QNAP_S3_CA_BUNDLE',
                    p_study_prefix_template := '{study_code}/'
                )
                """,
                (loc_id,),
            )
            assert int(cur.fetchone()[0]) == loc_id

            cur.execute(
                """
                SELECT addressing_style, data_classification, require_client_side_encryption,
                       key_provider_ref, credential_env_prefix, ca_bundle_env_var, study_prefix_template
                  FROM omics_clinical.storage_location
                 WHERE location_code = 'qnap-test-phi'
                """
            )
            row = cur.fetchone()
            assert row == (
                "path",
                "phi",
                True,
                "openbao-transit-primary",
                "QNAP_S3",
                "QNAP_S3_CA_BUNDLE",
                "{study_code}/",
            )

            # Verify no new platform/* classes were created for storage hardening
            cur.execute(
                """
                SELECT count(*) FROM "Meta"."Classes"
                 WHERE "Name" = 'omics/StorageLocation'
                """
            )
            assert int(cur.fetchone()[0]) == 1

            # Non-HTTPS s3_compatible endpoint must be rejected by DB CHECK constraint
            cur.execute("SAVEPOINT sp_http")
            with pytest.raises(psycopg.errors.CheckViolation):
                cur.execute(
                    """
                    UPDATE omics_clinical.storage_location
                       SET endpoint = 'http://qnap-test.local:9000'
                     WHERE location_code = 'qnap-test-phi'
                    """
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_http")

            # PHI endpoint with encryption disabled must be rejected by DB CHECK constraint
            cur.execute("SAVEPOINT sp_phi_no_enc")
            with pytest.raises(psycopg.errors.CheckViolation):
                cur.execute(
                    """
                    UPDATE omics_clinical.storage_location
                       SET require_client_side_encryption = FALSE
                     WHERE location_code = 'qnap-test-phi'
                    """
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_phi_no_enc")

            # PHI endpoint without key_provider_ref must be rejected by DB CHECK constraint
            cur.execute("SAVEPOINT sp_phi_no_kp")
            with pytest.raises(psycopg.errors.CheckViolation):
                cur.execute(
                    """
                    UPDATE omics_clinical.storage_location
                       SET key_provider_ref = NULL
                     WHERE location_code = 'qnap-test-phi'
                    """
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_phi_no_kp")
        conn.commit()

