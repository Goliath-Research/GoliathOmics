"""HIPAA leak-review, production fail-closed key-provider enforcement, and full-flow tests.

Covers three requirements:
1. Leak review: synthetic patient/sample/secret canaries must never appear in
   logs, exceptions, audit rows, or CLI JSON reports; `AuditReads = true`
   tables emit `portal.access_audit` rows on every read; production mode fails
   closed when no production KeyProvider / G3 key session is configured.
2. Full-flow end-to-end test: synthetic data runs through Patient G1 encryption,
   history scrub, SampleCode + Sample G1 encryption, hardened S3 GLTHENC1 upload
   + StoredObject Meta/audit, and legacy plaintext FASTQ re-encryption ->
   supersession -> gated deletion on live TLS PostgreSQL 18 + mocked S3.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import logging
import os
import secrets
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import MagicMock, patch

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

from goliath_app.security.envelope import REDACTED_PLACEHOLDER, is_encrypted_envelope
from goliath_app.security.key_providers import (
    KeyProvider,
    KeyProviderSecurityError,
    LocalKeyProvider,
    WrappedKeyResult,
)
from goliath_app.security.meta_fields import _assert_key_provider_allowed
from goliath_app.security.providers import SecretProviderError, key_provider_from_env
from goliath_omics.security.history_scrub import scrub_patient_restricted_history
from goliath_omics.security.migration import migrate_patient_restricted_fields
from goliath_omics.security.restricted_writes import (
    PATIENT_RESTRICTED_FIELDS,
    assert_key_provider_allowed_for_env,
    read_patient_meta_decrypted,
    write_patient_restricted_fields,
)
from goliath_omics.security.sample_restricted import (
    SAMPLE_RESTRICTED_FIELDS,
    migrate_sample_restricted_fields,
    read_sample_meta_decrypted,
    write_sample_restricted_fields,
)
from goliath_omics.security.storage_object_meta import (
    read_stored_object_meta_authorized,
    register_encrypted_stored_object_meta,
)
from methyl_domain.coded_ids import (
    CodedIdValidationError,
    generate_coded_id,
    validate_external_id,
    validate_patient_code,
    validate_sample_code,
    validate_storage_object_key,
)
from methyl_domain.deid_export import DeidentificationDetermination
from methyl_domain.fastq_storage import (
    S3ExplicitKeysCredentials,
    S3FastqSource,
)
from methyl_domain.storage_encryption import (
    MAGIC,
    LeaseBoundStorageKeySession,
    LocalDevStorageKeySession,
    StorageKeyProviderRequiredError,
    encrypt_file_streaming,
    resolve_storage_key_session,
)
from methyl_domain.storage_endpoint_policy import (
    StorageEndpointConfig,
    StorageEndpointPolicyError,
    _validate_env_var_name,
)
from methyl_worker.fastq_source import download_from_source
from methyl_worker.sample_archive import _prepare_deid_entry


def _load_script_module(name: str, rel_path: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


reenc_mod = _load_script_module("reenc_flow_cli", "scripts/reencrypt_legacy_storage_objects.py")
verify_ep_mod = _load_script_module("verify_ep_flow_cli", "scripts/verify_storage_endpoint.py")


# ---------------------------------------------------------------------------
# Synthetic canaries used across leak-review tests (never real patient data)
# ---------------------------------------------------------------------------
CANARY_NAME = "Elena Rostova-Canary"
CANARY_MRN = "MRN-99441122"
CANARY_SSN = "123-45-6789"
CANARY_EMAIL = "canary.subject@invalid.example"
CANARY_SECRET = "TopSecretS3Key-CANARY-9911"
CANARY_SAS = "sv=2025-01-01&sig=CANARY_SAS_TOKEN_VALUE"
CANARY_SAMPLE_LABEL = "LAB-CANARY-JOHN-DOE-8842"
CANARY_CLINICAL_NOTE = "PANTHER_CANARY_NOTE_DO_NOT_LEAK"
CANARY_EXT_ID = "EXT-CANARY-901Z"


def _make_local_kek_file(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "active_version": "v1",
                "keys": {"v1": base64.b64encode(os.urandom(32)).decode("ascii")},
            }
        ),
        encoding="utf-8",
    )
    return path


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
        data_key_id: str | None = None,
        aad: bytes = b"",
    ) -> bytes:
        raise AssertionError("unauthorized read must not unwrap keys")

    def rotate_kek(self) -> str:
        raise AssertionError("unauthorized read must not rotate keys")

    def destroy_key(self, data_key_id: str) -> None:
        raise AssertionError("unauthorized read must not destroy keys")


class _MockS3Client:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.metadata: dict[tuple[str, str], dict[str, str]] = {}

    def head_bucket(self, **kwargs: Any) -> dict[str, Any]:
        return {}

    def get_bucket_versioning(self, **kwargs: Any) -> dict[str, Any]:
        return {"Status": "Enabled"}

    def get_object_lock_configuration(self, **kwargs: Any) -> dict[str, Any]:
        return {"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled"}}

    def get_bucket_encryption(self, **kwargs: Any) -> dict[str, Any]:
        return {"ServerSideEncryptionConfiguration": {"Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]}}

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        body = kwargs["Body"]
        raw = body.read() if hasattr(body, "read") else bytes(body)
        self.objects[(kwargs["Bucket"], kwargs["Key"])] = raw
        self.metadata[(kwargs["Bucket"], kwargs["Key"])] = dict(kwargs.get("Metadata") or {})
        return {"ETag": '"mock-etag"'}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        return {"Body": io.BytesIO(self.objects[(kwargs["Bucket"], kwargs["Key"])])}

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        self.objects.pop((kwargs["Bucket"], kwargs["Key"]), None)
        return {}


class _FakeG3GatewayClient:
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
        return {
            "data_key_id": dk_id,
            "data_key_b64": base64.b64encode(dek).decode("ascii"),
            "lease_expires_at_utc": (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat(),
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
        return {
            "data_key_id": data_key_id,
            "data_key_b64": base64.b64encode(dek).decode("ascii"),
            "lease_expires_at_utc": (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat(),
        }


# ---------------------------------------------------------------------------
# Part A — Automated Leak Review & Production Fail-Closed Tests
# ---------------------------------------------------------------------------
def test_leak_review_no_phi_or_secrets_in_errors_or_logs(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.DEBUG)

    # 1. Coded-ID validators must report rule codes only, never echoing raw identifiers.
    for validator, bad in (
        (validate_patient_code, CANARY_NAME),
        (validate_patient_code, CANARY_SSN),
        (validate_patient_code, CANARY_EMAIL),
        (validate_patient_code, CANARY_MRN),
        (validate_sample_code, CANARY_MRN),
        (validate_sample_code, f"{CANARY_NAME} Sample"),
        (validate_external_id, CANARY_EMAIL),
        (validate_storage_object_key, f"STU01/{CANARY_NAME}.fastq.gz"),
    ):
        with pytest.raises(CodedIdValidationError) as exc_info:
            validator(bad)
        assert bad not in str(exc_info.value)

    # 2. Storage env-var validator and verify_storage_endpoint must never echo secret values.
    with pytest.raises(StorageEndpointPolicyError) as ep_exc:
        _validate_env_var_name(CANARY_SECRET, label="secret_key_env_var")
    assert CANARY_SECRET not in str(ep_exc.value)

    monkeypatch.setenv("QNAP_CANARY_AK", "AK_SYNTH_NAME_ONLY")
    monkeypatch.setenv("QNAP_CANARY_SK", CANARY_SECRET)
    cfg = StorageEndpointConfig(
        location_code="qnap-leak-test",
        vendor="qnap",
        endpoint_url="https://qnap-canary.invalid:9000",
        bucket="goliath-canary-phi",
        access_key_env_var="QNAP_CANARY_AK",
        secret_key_env_var="QNAP_CANARY_SK",
        credentials_file_env_var=None,
        ca_bundle_env_var=None,
        key_provider_ref="openbao-transit-primary",
    )
    report = verify_ep_mod.verify_storage_endpoint(
        cfg,
        write_probe=True,
        allow_local_dev_probe_key=True,
        s3_client=_MockS3Client(),
    )
    assert report["ok"] is True
    assert CANARY_SECRET not in json.dumps(report)

    # 3. FASTQ downloader must not dump credentials in empty-source errors or raw keys in logs.
    src_empty = S3FastqSource(
        bucket="goliath-canary",
        prefix=f"{CANARY_NAME}/reads/",
        credentials=S3ExplicitKeysCredentials(
            accessKeyId=CANARY_SAS,
            secretAccessKey=CANARY_SECRET,
        ),
    )
    empty_s3 = MagicMock()
    empty_paginator = MagicMock()
    empty_paginator.paginate.return_value = [{"Contents": []}]
    empty_s3.get_paginator.return_value = empty_paginator
    with patch("methyl_worker.fastq_source.build_s3_client", return_value=empty_s3):
        with pytest.raises(RuntimeError, match="No FASTQ files found") as fq_exc:
            download_from_source(src_empty, tmp_path / "empty_fq")
    assert CANARY_SAS not in str(fq_exc.value)
    assert CANARY_SECRET not in str(fq_exc.value)
    assert CANARY_NAME not in str(fq_exc.value)

    # Legacy plaintext download warning must hash object locator rather than logging raw patient names.
    legacy_s3_src = S3FastqSource(
        bucket="goliath-canary",
        prefix="legacy/",
        credentials=S3ExplicitKeysCredentials(accessKeyId="AK_CANARY", secretAccessKey=CANARY_SECRET),
    )
    legacy_key = f"legacy/{CANARY_NAME}_R1.fastq"
    mock_s3 = MagicMock()
    paginator = MagicMock()
    paginator.paginate.return_value = [
        {"Contents": [{"Key": legacy_key, "Size": 18, "LastModified": datetime(2026, 12, 16, tzinfo=timezone.utc)}]}
    ]
    mock_s3.get_paginator.return_value = paginator
    mock_s3.download_file.side_effect = lambda _b, _k, p, Config=None: Path(p).write_bytes(b"@r1\nACGT\n+\nIIII\n")

    with patch("methyl_worker.fastq_source.build_s3_client", return_value=mock_s3):
        download_from_source(legacy_s3_src, tmp_path / "legacy_out")

    # 4. Typed input validators for restricted Patient/Sample fields must never echo raw canary strings.
    with pytest.raises(ValueError) as age_exc:
        write_sample_restricted_fields(None, "tok", 1, age=CANARY_MRN)
    assert CANARY_MRN not in str(age_exc.value)

    # Finally confirm none of the sensitive canaries reached caplog output.
    logs = caplog.text
    for secret_canary in (CANARY_NAME, CANARY_MRN, CANARY_SSN, CANARY_EMAIL, CANARY_SECRET, CANARY_SAS, CANARY_SAMPLE_LABEL):
        assert secret_canary not in logs


def test_production_refuses_missing_or_local_key_provider_everywhere(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in ("GOLIATH_ENV", "NODE_ENV", "APP_ENV", "GOLIATH_REAL_DATA_TARGET", "GOLIATH_KEY_PROVIDER"):
        monkeypatch.delenv(var, raising=False)

    kek_file = _make_local_kek_file(tmp_path / "kek.json")
    dev_kp = LocalKeyProvider(kek_file, env={})
    dev_storage = LocalDevStorageKeySession(env={})

    sample_fq = tmp_path / "synthetic.fastq"
    sample_fq.write_bytes(b"@READ_1\nACGT\n+\nIIII\n")

    for prod_env in (
        {"GOLIATH_ENV": "production"},
        {"GOLIATH_REAL_DATA_TARGET": "1"},
    ):
        # GoliathApp fail-closed checks
        with pytest.raises((KeyProviderSecurityError, SecretProviderError)):
            key_provider_from_env(prod_env)
        with pytest.raises(KeyProviderSecurityError, match="not allowed in production"):
            key_provider_from_env(
                {**prod_env, "GOLIATH_KEY_PROVIDER": "local", "GOLIATH_LOCAL_KEK_FILE": str(kek_file)}
            )
        with pytest.raises(KeyProviderSecurityError, match="prohibited in production"):
            _assert_key_provider_allowed(dev_kp, env=prod_env)

        # GoliathOmics Patient / Sample fail-closed checks
        with pytest.raises(KeyProviderSecurityError, match="prohibited in production"):
            assert_key_provider_allowed_for_env(dev_kp, env=prod_env)

        with pytest.raises(KeyProviderSecurityError, match="prohibited in production"):
            write_sample_restricted_fields(
                None, "tok", 1, sample_name="LAB-SYNTH-1", key_provider=dev_kp, env=prod_env
            )

        # Storage key session + CLI fail-closed checks
        with pytest.raises(StorageKeyProviderRequiredError):
            LocalDevStorageKeySession(env=prod_env)
        with pytest.raises(StorageKeyProviderRequiredError):
            resolve_storage_key_session(allow_local_dev=True, env=prod_env)
        with pytest.raises(StorageKeyProviderRequiredError):
            resolve_storage_key_session(key_session=dev_storage, env=prod_env)
        with pytest.raises(StorageKeyProviderRequiredError):
            reenc_mod.apply_reencryption(
                None,
                endpoint="qnap-phi",
                study="TST01",
                s3_client=_MockS3Client(),
                key_session=dev_storage,
                env=prod_env,
            )
        with pytest.raises(StorageKeyProviderRequiredError):
            verify_ep_mod.verify_storage_endpoint(
                StorageEndpointConfig(
                    location_code="qnap-phi",
                    vendor="qnap",
                    endpoint_url="https://qnap.invalid:9000",
                    bucket="goliath-phi",
                    credentials_file_env_var=None,
                    ca_bundle_env_var=None,
                    key_provider_ref="openbao-transit-primary",
                ),
                write_probe=True,
                key_session=dev_storage,
                s3_client=_MockS3Client(),
                env=prod_env,
            )

    now_det = datetime.now(timezone.utc)
    active_det = DeidentificationDetermination(
        determination_id=1,
        study_id=101,
        basis="expert_determination",
        covered_file_kinds=("fastq", "h5", "qc_json", "manifest", "matrix"),
        determined_at_utc=now_det - timedelta(days=1),
        review_due_at_utc=now_det + timedelta(days=365),
        document_sha256="a" * 64,
        conditions="",
        status="active",
    )
    monkeypatch.setenv("GOLIATH_ENV", "production")
    with pytest.raises(StorageKeyProviderRequiredError):
        _prepare_deid_entry(
            local=sample_fq,
            study_code="TST01",
            staging_dir=tmp_path / "stage",
            determination=active_det,
            cpg_policy=None,
            key_session=None,
        )


# ---------------------------------------------------------------------------
# Part B — Full-Flow End-to-End Integration Test (PG 18 TLS + Mocked S3)
# ---------------------------------------------------------------------------
def _resolve_goliathapp_sql_dir() -> Path | None:
    candidates: list[Path] = []
    if os.environ.get("GOLIATH_APP_SQL_DIR"):
        candidates.append(Path(os.environ["GOLIATH_APP_SQL_DIR"]))
    candidates.extend(
        [
            REPO_ROOT / "_goliathapp_portal" / "workflow_engine" / "sql_pg",
            REPO_ROOT / "_goliathapp" / "workflow_engine" / "sql_pg",
            REPO_ROOT.parent / "GoliathApp" / "workflow_engine" / "sql_pg",
        ]
    )
    for cand in candidates:
        if (cand / "apply_schema.sh").is_file():
            return cand
    return None


@pytest.fixture(scope="module")
def pg_full_flow_env() -> Iterator[dict[str, str]]:
    if not shutil.which("psql"):
        pytest.skip("psql not installed")
    app_sql = _resolve_goliathapp_sql_dir()
    omics_apply = REPO_ROOT / "workflow_engine" / "sql_pg" / "apply_schema.sh"
    if app_sql is None or not omics_apply.is_file():
        pytest.skip("GoliathApp sql_pg checkout not available")
    assert app_sql is not None

    db_name = f"goliath_fullflow_{uuid.uuid4().hex[:8]}"
    env = os.environ.copy()
    env.setdefault("PGHOST", "127.0.0.1")
    env.setdefault("PGPORT", "5432")
    env.setdefault("PGUSER", "postgres")
    env.setdefault("PGPASSWORD", "postgres")
    env.setdefault("PGSSLMODE", "verify-full")

    probe = subprocess.run(
        ["psql", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", f'CREATE DATABASE "{db_name}"'],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip(f"PostgreSQL not reachable with {env['PGSSLMODE']}: {probe.stderr.strip()}")

    env["PGDATABASE"] = db_name
    try:
        subprocess.run(["bash", str(app_sql / "apply_schema.sh")], env=env, check=True, cwd=str(app_sql))
        subprocess.run(["bash", str(omics_apply)], env=env, check=True, cwd=str(omics_apply.parent))
        seed_env = {**env, "PYTHONPATH": str(REPO_ROOT / "src")}
        subprocess.run(
            [sys.executable, "-m", "goliath_omics.seed.meta_classes"],
            env=seed_env,
            check=True,
            cwd=str(REPO_ROOT),
        )
        yield env
    finally:
        subprocess.run(
            ["psql", "-d", "postgres", "-c", f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )


def _sql_lit(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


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
        sslmode=env.get("PGSSLMODE", "verify-full"),
        sslrootcert=env.get("PGSSLROOTCERT") or None,
    )


def _setup_session(
    env: dict[str, str],
    *,
    tag: str,
    scope_id: int,
    permissions: list[str],
    role_prefix: str,
) -> tuple[int, str]:
    uid = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Users" (email, "FullName", "Active")
            VALUES ({_sql_lit(f'{role_prefix}-{tag.lower()}@goliath.example')}, {_sql_lit(role_prefix + ' ' + tag)}, 1)
            RETURNING "ID"
            """,
            env,
        )
    )
    role_id = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Roles" ("Name", "BypassScope")
            VALUES ({_sql_lit(f'{role_prefix}_{tag.lower()}')}, false)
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
            INSERT INTO "RBAC"."Sessions" ("UserID", "Created", "ActiveScopeID", "AuthenticatedAtUtc", "MfaVerified")
            VALUES ({uid}, now(), {scope_id}, now(), true)
            RETURNING "ID"
            """,
            env,
        )
    )
    _psql(f'INSERT INTO "RBAC"."Session_Roles" ("SessionID", "RoleID") VALUES ({sess_id}, {role_id})', env)
    _psql(
        f"""
        INSERT INTO "RBAC"."SessionTokens" ("SessionID", "TokenHash", "ExpiresAtUtc", "LastRefreshedAtUtc")
        VALUES ({sess_id}, wf.wf_sha256_text({_sql_lit(tok)}), now() + interval '8 hours', now())
        """,
        env,
    )
    return uid, tok


def test_hipaa_full_flow_patient_to_encrypted_file_to_reencryption(
    pg_full_flow_env: dict[str, str],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Single end-to-end synthetic flow:
    Patient G1 encryption + read audit -> history scrub -> SampleCode & Sample G1
    encryption + read audit -> hardened S3 GLTHENC1 upload + StoredObject Meta/audit
    -> legacy plaintext FASTQ re-encryption -> supersession -> owner-approved delete.
    """
    caplog.set_level(logging.INFO)
    env = pg_full_flow_env
    tag = f"F{uuid.uuid4().hex[:3].upper()}X{uuid.uuid4().hex[:3].upper()}"
    scope_id = int(_psql(f"SELECT scope_id FROM portal.sp_organization_create({_sql_lit('Org-' + tag)})", env))

    admin_uid, admin_tok = _setup_session(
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
        role_prefix="fullflow_admin",
    )
    reader_uid, reader_tok = _setup_session(
        env,
        tag=f"R{tag}",
        scope_id=scope_id,
        permissions=["meta.object.read", "meta.schema.read"],
        role_prefix="fullflow_reader",
    )
    kp = LocalKeyProvider(_make_local_kek_file(tmp_path / "kek.json"), env={})

    # 1. Institution + O23 attestation + fail-closed plaintext Patients rejection + G1 write/read/audit
    inst_id = int(
        _psql(f'INSERT INTO portal."Institutions" ("Name") VALUES ({_sql_lit("Inst-" + tag)}) RETURNING "ID"', env)
    )
    _psql(
        f"""
        INSERT INTO omics_clinical.institution_code_policy (institution_id, external_id_purpose)
        VALUES ({inst_id}, 'secondary_partner_code')
        ON CONFLICT (institution_id) DO UPDATE SET external_id_purpose = 'secondary_partner_code'
        """,
        env,
    )
    _psql(
        f"""
        SELECT omics_clinical.sp_institution_code_attest(
          {inst_id}, {admin_uid}, 'v1', true, true, true, now() + interval '365 days', {_sql_lit('a' * 64)}
        )
        """,
        env,
    )
    with pytest.raises(RuntimeError, match="restricted_plaintext_forbidden"):
        _psql(
            f"""
            INSERT INTO portal."Patients" ("InstitutionID", "Name", "Sex", "ExternalID")
            VALUES ({inst_id}, {_sql_lit('PAT-' + tag)}, 'F', {_sql_lit(CANARY_EXT_ID)})
            """,
            env,
        )

    pat_code = f"PT-{tag}"
    pat_id = int(
        _psql(
            f"""
            INSERT INTO portal."Patients" ("InstitutionID", "Name", "Sex")
            VALUES ({inst_id}, {_sql_lit(pat_code)}, 'F')
            RETURNING "ID"
            """,
            env,
        )
    )

    with _connect(env) as conn:
        pat_meta_obj_id = write_patient_restricted_fields(
            conn,
            admin_tok,
            pat_id,
            external_id=CANARY_EXT_ID,
            year_born=1981,
            key_provider=kp,
        )
        conn.commit()

        with conn.cursor() as cur:
            cur.execute('SELECT "ExternalID", "YearBorn" FROM portal."Patients" WHERE "ID" = %s', (pat_id,))
            assert cur.fetchone() == (None, None)
            cur.execute(
                'SELECT "Data" FROM "Meta"."ObjValues" WHERE "ObjID" = %s '
                'AND "ClassID" = (SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = \'omics/Patient\')',
                (pat_meta_obj_id,),
            )
            pat_doc = cur.fetchone()[0]
            for fld in PATIENT_RESTRICTED_FIELDS:
                assert is_encrypted_envelope(pat_doc[fld])

        # Unauthorized reader gets [REDACTED] without touching KEK; authorized reader decrypts.
        pat_redacted = read_patient_meta_decrypted(
            conn, reader_tok, pat_id, key_provider=_SpyRefusingKeyProvider()
        )["document"]
        assert pat_redacted["external_id"] == REDACTED_PLACEHOLDER
        assert pat_redacted["year_born"] == REDACTED_PLACEHOLDER

        pat_decrypted = read_patient_meta_decrypted(conn, admin_tok, pat_id, key_provider=kp)["document"]
        assert pat_decrypted["external_id"] == CANARY_EXT_ID
        assert pat_decrypted["year_born"] == 1981

        # Verify read audit recorded for omics/Patient (AuditReads = true).
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT count(*) FROM portal.access_audit a
                JOIN "Meta"."Classes" c ON c."ID" = a.class_id
                WHERE c."Name" = 'omics/Patient'
                  AND a.actor_user_id IN (%s, %s)
                  AND (%s = ANY(a.object_ids) OR a.row_count >= 1)
                """,
                (admin_uid, reader_uid, pat_meta_obj_id),
            )
            assert int(cur.fetchone()[0]) >= 2

        # 2. History scrub dry-run -> apply + ledger verification
        scrub_dry = scrub_patient_restricted_history(conn, admin_tok, apply=False)
        assert scrub_dry.mode == "dry-run"
        scrub_apply = scrub_patient_restricted_history(conn, admin_tok, apply=True)
        assert scrub_apply.mode == "apply"
        assert scrub_apply.ledger_verify_failures_all == 0

        # Also exercise idempotent migration dry-run on already-encrypted Patient rows.
        pat_mig_dry = migrate_patient_restricted_fields(conn, admin_tok, apply=False)
        assert pat_mig_dry.patients_with_plaintext_before == 0

    # 3. SampleCode + Sample G1 encryption + read audit
    with pytest.raises(RuntimeError, match="restricted_plaintext_forbidden"):
        _psql(
            f'INSERT INTO portal."Samples" ("PatientID", "SampleName") VALUES ({pat_id}, {_sql_lit(CANARY_SAMPLE_LABEL)})',
            env,
        )

    smp_row = _psql(
        f"""
        SELECT sample_id, sample_code
        FROM omics_clinical.fn_semantic_sample_create(
          {admin_uid},
          jsonb_build_object('patient_id', {pat_id}, 'bmi', 23.4, 'stage', 'I')
        )
        """,
        env,
    )
    smp_id_str, sample_code = smp_row.split("|")
    sample_id = int(smp_id_str)
    assert sample_code.startswith("SMP-")

    with _connect(env) as conn:
        smp_meta_obj_id = write_sample_restricted_fields(
            conn,
            admin_tok,
            sample_id,
            sample_name=CANARY_SAMPLE_LABEL,
            age=58,
            height=176,
            weight=72,
            extras={"note": CANARY_CLINICAL_NOTE},
            key_provider=kp,
        )
        conn.commit()

        smp_redacted = read_sample_meta_decrypted(
            conn, reader_tok, smp_meta_obj_id, key_provider=_SpyRefusingKeyProvider()
        )["document"]
        for fld in SAMPLE_RESTRICTED_FIELDS:
            assert smp_redacted[fld] == REDACTED_PLACEHOLDER

        smp_dec = read_sample_meta_decrypted(conn, admin_tok, smp_meta_obj_id, key_provider=kp)["document"]
        assert smp_dec["sample_name"] == CANARY_SAMPLE_LABEL
        assert smp_dec["extras"] == {"note": CANARY_CLINICAL_NOTE}

        smp_mig_dry = migrate_sample_restricted_fields(conn, admin_tok, apply=False)
        assert smp_mig_dry.samples_with_plaintext_before == 0

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT count(*) FROM portal.access_audit a
                JOIN "Meta"."Classes" c ON c."ID" = a.class_id
                WHERE c."Name" = 'omics/Sample'
                  AND a.actor_user_id IN (%s, %s)
                  AND (%s = ANY(a.object_ids) OR a.row_count >= 1)
                """,
                (admin_uid, reader_uid, smp_meta_obj_id),
            )
            assert int(cur.fetchone()[0]) >= 2

        # 4. Hardened QNAP S3 endpoint + GLTHENC1 upload + StoredObject Meta registration & read audit
        with conn.cursor() as cur:
            cur.execute(
                "SELECT omics_clinical.sp_storage_vendor_upsert('qnap-flow', 'QNAP Flow Mock', 'signed', now(), %s, '')",
                ("c" * 64,),
            )
            vendor_id = int(cur.fetchone()[0])
            endpoint_code = "qnap-fullflow-phi"
            bucket = "goliath-fullflow-phi"
            cur.execute(
                """
                SELECT omics_clinical.sp_storage_location_upsert(
                  %s, 'QNAP FullFlow PHI', %s, 's3_compatible', 1::smallint,
                  'https://qnap-fullflow.invalid:9000', %s, 'us-east-1',
                  NULL, NULL, %s, true, true, true, now(), 'ACTIVE'
                )
                """,
                (endpoint_code, vendor_id, bucket, endpoint_code),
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
        conn.commit()

        s3 = _MockS3Client()
        fake_gw = _FakeG3GatewayClient()
        study_code = "TST88"
        now_utc = datetime(2026, 12, 16, 19, 30, 0, tzinfo=timezone.utc)

        # Synthetic FASTQ encrypted via G3 LeaseBoundStorageKeySession -> upload -> Meta register -> read audit.
        pt_fq = tmp_path / "synth_read.fastq"
        ct_fq = tmp_path / "synth_read.fastq.enc"
        synth_payload = b"@SYNTH_FLOW_READ_1\nACGTACGTACGTACGTACGT\n+\nIIIIIIIIIIIIIIIIIIII\n"
        pt_fq.write_bytes(synth_payload)
        enc_key = f"{study_code}/{uuid.uuid4()}.fastq"

        with LeaseBoundStorageKeySession(
            client=fake_gw,
            worker_id=7,
            identity_token="tok-fullflow-worker",
            node_execution_id=7001,
        ) as lease_session:
            dk_id, dek = lease_session.issue_key(
                storage_endpoint_name=endpoint_code,
                object_key=enc_key,
                subject_code=pat_code,
            )
            enc_res = encrypt_file_streaming(
                pt_fq,
                ct_fq,
                data_key=dek,
                data_key_id=dk_id,
                storage_endpoint_name=endpoint_code,
                object_key=enc_key,
                subject_code=pat_code,
                chunk_size=1024,
            )
            ct_bytes = ct_fq.read_bytes()
            assert ct_bytes.startswith(MAGIC)
            assert b"SYNTH_FLOW_READ_1" not in ct_bytes
            assert b"ACGTACGTACGT" not in ct_bytes
            s3.put_object(
                Bucket=bucket,
                Key=enc_key,
                Body=ct_bytes,
                Metadata={"content-sha256": enc_res.ciphertext_sha256, "format-version": "1"},
            )

        reg = register_encrypted_stored_object_meta(
            conn,
            location_id=loc_id,
            record={
                "object_key": enc_key,
                "subject_code": pat_code,
                "file_kind": "fastq",
                "plaintext_sha256": enc_res.plaintext_sha256,
                "ciphertext_sha256": enc_res.ciphertext_sha256,
                "data_key_id": enc_res.data_key_id,
                "size_bytes": enc_res.ciphertext_size,
            },
            actor_user_id=admin_uid,
        )
        with conn.cursor() as cur:
            cur.execute(
                'INSERT INTO portal."ScopedMetaObjects" ("ObjID", "ScopeID") VALUES (%s, %s) ON CONFLICT DO NOTHING',
                (reg.meta_obj_id, scope_id),
            )
        conn.commit()

        meta_obj = read_stored_object_meta_authorized(conn, admin_tok, reg.meta_obj_id)
        assert meta_obj["document"]["data_key_id"] == enc_res.data_key_id
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT count(*) FROM portal.access_audit a
                JOIN "Meta"."Classes" c ON c."ID" = a.class_id
                WHERE c."Name" = 'omics/StoredObject'
                  AND a.actor_user_id = %s
                  AND %s = ANY(a.object_ids)
                """,
                (admin_uid, reg.meta_obj_id),
            )
            assert int(cur.fetchone()[0]) >= 1

        # 5. Legacy plaintext FASTQ -> dry-run inventory -> PR-F re-encrypt -> supersede -> owner-approved delete
        legacy_bytes = b"@LEGACY_SYNTH_READ\nTGCATGCATGCATGCA\n+\nHHHHHHHHHHHHHHHH\n"
        legacy_sha = hashlib.sha256(legacy_bytes).hexdigest()
        legacy_key = f"{study_code}/{uuid.uuid4()}.fastq"
        s3.put_object(Bucket=bucket, Key=legacy_key, Body=legacy_bytes)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT omics_clinical.sp_stored_object_register(
                  %s, %s, %s, 'fastq', %s, %s, NULL, NULL, NULL, 'NONE', %s
                )
                """,
                (loc_id, legacy_key, pat_code, legacy_sha, len(legacy_bytes), admin_uid),
            )
            legacy_obj_id = int(cur.fetchone()[0])
        conn.commit()

        inv = reenc_mod.inventory_legacy_objects(conn, endpoint=endpoint_code, study=study_code, now_utc=now_utc)
        assert inv["totals"]["legacy_plaintext_count"] == 1
        assert inv["totals"]["encrypted_active_count"] == 1

        with LeaseBoundStorageKeySession(
            client=fake_gw,
            worker_id=8,
            identity_token="tok-fullflow-reenc",
            node_execution_id=7002,
        ) as reenc_session:
            reenc_res = reenc_mod.apply_reencryption(
                conn,
                endpoint=endpoint_code,
                study=study_code,
                s3_client=s3,
                bucket=bucket,
                key_session=reenc_session,
                batch_size=10,
                chunk_size=1024,
                actor_user_id=admin_uid,
                now_utc=now_utc,
            )
        assert reenc_res["reencrypted_count"] == 1

        del_res = reenc_mod.delete_superseded_plaintext(
            conn,
            endpoint=endpoint_code,
            study=study_code,
            s3_client=s3,
            owner_approved=True,
            bucket=bucket,
            batch_size=10,
            actor_user_id=admin_uid,
            now_utc=now_utc,
        )
        assert del_res["deleted_count"] == 1
        assert (bucket, legacy_key) not in s3.objects

        with conn.cursor() as cur:
            cur.execute(
                "SELECT status, superseded_by_object_id FROM omics_clinical.stored_object WHERE id = %s",
                (legacy_obj_id,),
            )
            st, repl_id = cur.fetchone()
            assert st == "DELETED" and repl_id is not None

            cur.execute("SELECT status, object_key FROM omics_clinical.stored_object WHERE id = %s", (repl_id,))
            repl_st, repl_key = cur.fetchone()
            assert repl_st == "VERIFIED"
            assert s3.objects[(bucket, repl_key)].startswith(MAGIC)

            # 6. Global ledger verification + leak sweep across audit logs, events, reports, and caplog
            cur.execute("SELECT count(*) FROM portal.fn_ledger_verify_all()")
            assert int(cur.fetchone()[0]) == 0

            cur.execute(
                """
                SELECT
                  (SELECT coalesce(jsonb_agg(row_to_json(a)), '[]'::jsonb)::text FROM portal.access_audit a),
                  (SELECT coalesce(jsonb_agg(row_to_json(s)), '[]'::jsonb)::text FROM portal.security_admin_audit s),
                  (SELECT coalesce(jsonb_agg(row_to_json(e)), '[]'::jsonb)::text FROM omics_clinical.stored_object_event e),
                  (SELECT coalesce(jsonb_agg(row_to_json(r)), '[]'::jsonb)::text FROM omics_clinical.record_history r)
                """
            )
            audit_dump = " ".join(str(x) for x in cur.fetchone())

        report_dump = json.dumps(
            {
                "inv": inv,
                "reenc": reenc_res,
                "del": del_res,
                "scrub": scrub_apply.to_dict(),
            }
        )
        combined_surfaces = "\n".join([caplog.text, audit_dump, report_dump])
        for canary in (CANARY_EXT_ID, CANARY_SAMPLE_LABEL, CANARY_CLINICAL_NOTE, "SYNTH_FLOW_READ_1", "LEGACY_SYNTH_READ"):
            assert canary not in combined_surfaces
