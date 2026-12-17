"""Tests for PR-F: Legacy plaintext FASTQ re-encryption CLI and omics/StoredObject supersession.

Uses mocked S3 and synthetic data only — never connects to any real QNAP, real
bucket, or production Neon database.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import psycopg
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (
    REPO_ROOT / "src",
    REPO_ROOT / "packages" / "methyldomain",
    REPO_ROOT / "packages" / "methylutils",
    REPO_ROOT / "workers",
):
    _ps = str(_p)
    if _ps not in sys.path:
        sys.path.insert(0, _ps)

from methyl_domain.coded_ids import generate_coded_id
from methyl_domain.storage_encryption import (
    MAGIC,
    LeaseBoundStorageKeySession,
    StorageKeyProviderRequiredError,
)

_REENC_SPEC = importlib.util.spec_from_file_location(
    "reencrypt_legacy_storage_objects",
    REPO_ROOT / "scripts" / "reencrypt_legacy_storage_objects.py",
)
assert _REENC_SPEC is not None and _REENC_SPEC.loader is not None
reenc_mod = importlib.util.module_from_spec(_REENC_SPEC)
sys.modules["reencrypt_legacy_storage_objects"] = reenc_mod
_REENC_SPEC.loader.exec_module(reenc_mod)


class _MockS3Client:
    """In-memory mocked S3 client for streaming re-encryption and gated delete tests."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.metadata: dict[tuple[str, str], dict[str, str]] = {}
        self.deleted_keys: list[tuple[str, str]] = []

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        bucket = kwargs["Bucket"]
        key = kwargs["Key"]
        body = kwargs["Body"]
        raw = body.read() if hasattr(body, "read") else bytes(body)
        self.objects[(bucket, key)] = raw
        self.metadata[(bucket, key)] = dict(kwargs.get("Metadata") or {})
        return {"ETag": '"mock-etag"'}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        bucket = kwargs["Bucket"]
        key = kwargs["Key"]
        return {"Body": io.BytesIO(self.objects[(bucket, key)])}

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        bucket = kwargs["Bucket"]
        key = kwargs["Key"]
        self.objects.pop((bucket, key), None)
        self.deleted_keys.append((bucket, key))
        return {}


class _FakeG3GatewayClient:
    """In-memory fake GoliathApp G3 data-key broker for LeaseBoundStorageKeySession."""

    def __init__(self) -> None:
        self._keys: dict[str, tuple[str, str, bytes]] = {}

    def issue_storage_data_key(
        self,
        *,
        worker_id: int,
        identity_token: str,
        node_execution_id: int,
        storage_endpoint_name: str,
        object_key: str,
        subject_ref: str,
    ) -> dict[str, Any]:
        dk_id = str(uuid.uuid4())
        dek = secrets.token_bytes(32)
        self._keys[dk_id] = (storage_endpoint_name, object_key, dek)
        expires = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
        return {
            "data_key_id": dk_id,
            "data_key_b64": base64.b64encode(dek).decode("ascii"),
            "lease_expires_at_utc": expires,
        }

    def release_storage_data_key(
        self,
        *,
        worker_id: int,
        identity_token: str,
        node_execution_id: int,
        data_key_id: str,
        storage_endpoint_name: str,
        object_key: str,
    ) -> dict[str, Any]:
        ep, key, dek = self._keys[data_key_id]
        assert ep == storage_endpoint_name and key == object_key
        expires = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
        return {
            "data_key_id": data_key_id,
            "data_key_b64": base64.b64encode(dek).decode("ascii"),
            "lease_expires_at_utc": expires,
        }


def test_reencrypt_cli_policy_gates_fail_closed() -> None:
    """Unit tests for fail-closed CLI guards (no DB or S3 required)."""
    with pytest.raises(reenc_mod.ReencryptionPolicyError, match="--endpoint"):
        reenc_mod.apply_reencryption(None, endpoint="", study="STU01", s3_client=_MockS3Client())

    with pytest.raises(reenc_mod.ReencryptionPolicyError, match="--study"):
        reenc_mod.apply_reencryption(None, endpoint="qnap-phi", study="", s3_client=_MockS3Client())

    with pytest.raises(StorageKeyProviderRequiredError):
        reenc_mod.apply_reencryption(
            None,
            endpoint="qnap-phi",
            study="STU01",
            s3_client=_MockS3Client(),
            allow_local_dev_keys=True,
            env={"GOLIATH_ENV": "production"},
        )

    with pytest.raises(reenc_mod.ReencryptionPolicyError, match="--owner-approved"):
        reenc_mod.delete_superseded_plaintext(
            None,
            endpoint="qnap-phi",
            study="STU01",
            s3_client=_MockS3Client(),
            owner_approved=False,
        )


@pytest.fixture(scope="module")
def pg_reencrypt_env() -> Iterator[dict[str, str]]:
    if not shutil.which("psql"):
        pytest.skip("psql not installed")
    app_sql = Path(
        os.environ.get(
            "GOLIATH_APP_SQL_DIR",
            str(REPO_ROOT / "_goliathapp" / "workflow_engine" / "sql_pg"),
        )
    )
    omics_apply = REPO_ROOT / "workflow_engine" / "sql_pg" / "apply_schema.sh"
    if not (app_sql / "apply_schema.sh").is_file() or not omics_apply.is_file():
        pytest.skip("GoliathApp sql_pg checkout not available")

    db_name = f"goliath_reenc_{uuid.uuid4().hex[:8]}"
    env = os.environ.copy()
    env.setdefault("PGHOST", "127.0.0.1")
    env.setdefault("PGPORT", "5432")
    env.setdefault("PGUSER", "postgres")
    env.setdefault("PGPASSWORD", "postgres")
    env.setdefault("PGSSLMODE", "verify-full")

    try:
        subprocess.run(
            ["psql", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", f'CREATE DATABASE "{db_name}"'],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        pytest.skip(f"Local PostgreSQL not reachable: {exc.stderr.strip()}")

    env["PGDATABASE"] = db_name
    try:
        subprocess.run(["bash", str(app_sql / "apply_schema.sh")], env=env, check=True, capture_output=True, text=True)
        subprocess.run(["bash", str(omics_apply)], env=env, check=True, capture_output=True, text=True)
        yield env
    finally:
        subprocess.run(
            ["psql", "-d", "postgres", "-c", f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )


def _connect(env: dict[str, str]) -> psycopg.Connection[Any]:
    return psycopg.connect(
        host=env["PGHOST"],
        port=int(env["PGPORT"]),
        user=env["PGUSER"],
        password=env["PGPASSWORD"],
        dbname=env["PGDATABASE"],
        sslmode=env.get("PGSSLMODE", "verify-full"),
        sslrootcert=env.get("PGSSLROOTCERT") or None,
    )


def test_reencrypt_dry_run_apply_resume_and_gated_delete_e2e(pg_reencrypt_env: dict[str, str]) -> None:
    """Full PR-F workflow on scratch PG 18 + mocked S3 + LeaseBoundStorageKeySession."""
    s3 = _MockS3Client()
    bucket = "goliath-omics-raw-phi"
    endpoint = "qnap-reenc-test"
    study = "STU99"
    now_utc = datetime(2026, 12, 16, 14, 30, 0, tzinfo=timezone.utc)

    pt_1 = b"@SYNTH_READ_1\nACGTACGTACGTACGT\n+\nIIIIIIIIIIIIIIII\n"
    pt_2 = b"@SYNTH_READ_2\nTGCATGCATGCATGCA\n+\nHHHHHHHHHHHHHHHH\n"
    sha_1 = hashlib.sha256(pt_1).hexdigest()
    sha_2 = hashlib.sha256(pt_2).hexdigest()
    key_1 = f"{study}/{uuid.uuid4()}.fastq"
    key_2 = f"{study}/{uuid.uuid4()}.fastq"
    subj_1 = generate_coded_id("PAT")
    subj_2 = generate_coded_id("PAT")

    s3.put_object(Bucket=bucket, Key=key_1, Body=pt_1)
    s3.put_object(Bucket=bucket, Key=key_2, Body=pt_2)

    with _connect(pg_reencrypt_env) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT omics_clinical.sp_storage_vendor_upsert('qnap-reenc-v', 'QNAP Mock', 'signed', now(), %s, '')",
                ("e" * 64,),
            )
            vendor_id = int(cur.fetchone()[0])
            cur.execute(
                """
                SELECT omics_clinical.sp_storage_location_upsert(
                  %s, 'QNAP Reenc Test', %s, 's3_compatible', 1::smallint,
                  'https://qnap-mock.local:9000', %s, 'us-east-1',
                  NULL, NULL, %s, true, true, true, now(), 'ACTIVE'
                )
                """,
                (endpoint, vendor_id, bucket, endpoint),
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

            # Register two legacy plaintext FASTQs: #1 unlocked, #2 Object-Locked into the future.
            cur.execute(
                """
                SELECT omics_clinical.sp_stored_object_register(
                  %s, %s, %s, 'fastq', %s, %s, NULL, NULL, NULL, 'NONE', NULL
                )
                """,
                (loc_id, key_1, subj_1, sha_1, len(pt_1)),
            )
            legacy_id_1 = int(cur.fetchone()[0])

            locked_until = now_utc + timedelta(days=30)
            cur.execute(
                """
                SELECT omics_clinical.sp_stored_object_register(
                  %s, %s, %s, 'fastq', %s, %s, NULL, NULL, %s::timestamptz, 'GOVERNANCE', NULL
                )
                """,
                (loc_id, key_2, subj_2, sha_2, len(pt_2), locked_until),
            )
            legacy_id_2 = int(cur.fetchone()[0])
        conn.commit()

        # 1. Dry-run inventory: counts and sizes only; NEVER leaks subject_code or object_key.
        inv = reenc_mod.inventory_legacy_objects(conn, endpoint=endpoint, study=study, now_utc=now_utc)
        assert inv["mode"] == "dry-run"
        assert inv["totals"]["legacy_plaintext_count"] == 2
        assert inv["totals"]["legacy_plaintext_bytes"] == len(pt_1) + len(pt_2)
        inv_json = json.dumps(inv)
        assert subj_1 not in inv_json and subj_2 not in inv_json
        assert key_1 not in inv_json and key_2 not in inv_json

        # 2. Apply batch 1 (batch_size=1) via LeaseBoundStorageKeySession -> resumable!
        fake_gw = _FakeG3GatewayClient()
        with LeaseBoundStorageKeySession(
            client=fake_gw,
            worker_id=42,
            identity_token="tok-synth-pr-f",
            node_execution_id=9001,
        ) as lease_session:
            res_b1 = reenc_mod.apply_reencryption(
                conn,
                endpoint=endpoint,
                study=study,
                s3_client=s3,
                bucket=bucket,
                key_session=lease_session,
                batch_size=1,
                chunk_size=1024,
                now_utc=now_utc,
            )
            assert res_b1["reencrypted_count"] == 1
            assert res_b1["reencrypted_bytes"] == len(pt_1)
            assert subj_1 not in json.dumps(res_b1)

            # Apply batch 2 (remaining 1 object)
            res_b2 = reenc_mod.apply_reencryption(
                conn,
                endpoint=endpoint,
                study=study,
                s3_client=s3,
                bucket=bucket,
                key_session=lease_session,
                batch_size=10,
                chunk_size=1024,
                now_utc=now_utc,
            )
            assert res_b2["reencrypted_count"] == 1
            assert res_b2["reencrypted_bytes"] == len(pt_2)

            # 3. Idempotent rerun: 0 objects left to re-encrypt!
            res_b3 = reenc_mod.apply_reencryption(
                conn,
                endpoint=endpoint,
                study=study,
                s3_client=s3,
                bucket=bucket,
                key_session=lease_session,
                batch_size=10,
                now_utc=now_utc,
            )
            assert res_b3["reencrypted_count"] == 0

        # Verify Meta rows & append-only ledger integrity
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT status, superseded_by_object_id, superseded_at_utc
                FROM omics_clinical.stored_object
                WHERE id IN (%s, %s)
                ORDER BY id ASC
                """,
                (legacy_id_1, legacy_id_2),
            )
            leg_rows = cur.fetchall()
            assert len(leg_rows) == 2
            for st, repl_id, sup_at in leg_rows:
                assert st == "SUPERSEDED"
                assert repl_id is not None
                assert sup_at is not None

            repl_id_1 = int(leg_rows[0][1])
            cur.execute(
                """
                SELECT object_key, status, data_key_id, ciphertext_sha256, key_provider_ref
                FROM omics_clinical.stored_object
                WHERE id = %s
                """,
                (repl_id_1,),
            )
            new_key_1, new_status_1, dk_id_1, ct_sha_1, kp_ref_1 = cur.fetchone()
            assert new_key_1 != key_1
            assert new_status_1 == "VERIFIED"
            assert dk_id_1 is not None and ct_sha_1 is not None
            assert kp_ref_1 == "openbao-transit-primary"
            assert s3.objects[(bucket, new_key_1)].startswith(MAGIC)
            assert b"ACGTACGTACGT" not in s3.objects[(bucket, new_key_1)]

            cur.execute("SELECT count(*) FROM portal.fn_ledger_verify_all()")
            assert int(cur.fetchone()[0]) == 0

        # 4. Separate gated --delete-plaintext --owner-approved:
        #    Deletes ONLY unlocked legacy_id_1; skips Object-Locked legacy_id_2!
        del_res = reenc_mod.delete_superseded_plaintext(
            conn,
            endpoint=endpoint,
            study=study,
            s3_client=s3,
            owner_approved=True,
            bucket=bucket,
            batch_size=10,
            now_utc=now_utc,
        )
        assert del_res["deleted_count"] == 1
        assert del_res["deleted_bytes"] == len(pt_1)
        assert del_res["skipped_locked_count"] == 1
        assert (bucket, key_1) not in s3.objects
        assert (bucket, key_2) in s3.objects  # locked object untouched!
        assert (bucket, new_key_1) in s3.objects  # encrypted replacement untouched!

        # Idempotent delete rerun (only locked object remains SUPERSEDED -> skipped)
        del_res_2 = reenc_mod.delete_superseded_plaintext(
            conn,
            endpoint=endpoint,
            study=study,
            s3_client=s3,
            owner_approved=True,
            bucket=bucket,
            batch_size=10,
            now_utc=now_utc,
        )
        assert del_res_2["deleted_count"] == 0
        assert del_res_2["skipped_locked_count"] == 1

        with conn.cursor() as cur:
            cur.execute("SELECT status, deleted_at_utc FROM omics_clinical.stored_object WHERE id = %s", (legacy_id_1,))
            assert cur.fetchone()[0] == "DELETED"
            cur.execute("SELECT count(*) FROM portal.fn_ledger_verify_all()")
            assert int(cur.fetchone()[0]) == 0
