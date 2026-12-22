"""Tests for PR-E: QNAP S3-compatible storage endpoint hardening, key wiring, and verify script.

All tests use mocked S3 clients and synthetic data only — never connecting to any
real QNAP or external service.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import boto3
import pytest
from botocore.exceptions import ClientError

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "packages" / "methyldomain"))
sys.path.insert(0, str(REPO_ROOT / "packages" / "methylutils"))
sys.path.insert(0, str(REPO_ROOT / "workers"))

from methyl_domain.coded_ids import generate_coded_id
from methyl_domain.deid_export import DeidentificationDetermination
from methyl_domain.sample_storage import S3SampleDestination
from methyl_domain.storage_encryption import MAGIC, LocalDevStorageKeySession
from methyl_domain.storage_endpoint_policy import (
    DEFAULT_NON_PHI_BUCKET,
    DEFAULT_PHI_BUCKET,
    PhiBucketRoutingError,
    PhiEndpointEncryptionRequiredError,
    StorageEndpointConfig,
    StorageEndpointPolicyError,
    assert_bucket_classification_routing,
    assert_phi_endpoint_encrypted,
    check_credential_presence_by_name,
    is_qnap_endpoint,
    resolve_ca_bundle_path,
    resolve_env_credentials_by_name,
    study_object_prefix,
    validate_endpoint_policy,
)
from methyl_worker.cloud_transfer import build_s3_client
from methyl_worker.sample_archive import archive_sample

_VERIFY_SPEC = importlib.util.spec_from_file_location(
    "verify_storage_endpoint",
    REPO_ROOT / "scripts" / "verify_storage_endpoint.py",
)
assert _VERIFY_SPEC is not None and _VERIFY_SPEC.loader is not None
verify_mod = importlib.util.module_from_spec(_VERIFY_SPEC)
_VERIFY_SPEC.loader.exec_module(verify_mod)


class _StubS3Client:
    """In-memory S3 stub recording all calls for unit tests."""

    def __init__(
        self,
        *,
        versioning_status: str = "Enabled",
        object_lock_enabled: str | None = "Enabled",
        sse_algorithm: str | None = "AES256",
        object_lock_error: str | None = None,
    ) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.objects: dict[tuple[str, str], bytes] = {}
        self.versioning_status = versioning_status
        self.object_lock_enabled = object_lock_enabled
        self.sse_algorithm = sse_algorithm
        self.object_lock_error = object_lock_error

    def head_bucket(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("head_bucket", kwargs))
        return {}

    def get_bucket_versioning(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("get_bucket_versioning", kwargs))
        return {"Status": self.versioning_status}

    def get_object_lock_configuration(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("get_object_lock_configuration", kwargs))
        if self.object_lock_error:
            raise ClientError(
                {"Error": {"Code": self.object_lock_error, "Message": "unsupported"}},
                "GetObjectLockConfiguration",
            )
        return {"ObjectLockConfiguration": {"ObjectLockEnabled": self.object_lock_enabled}}

    def get_bucket_encryption(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("get_bucket_encryption", kwargs))
        if not self.sse_algorithm:
            raise ClientError(
                {"Error": {"Code": "ServerSideEncryptionConfigurationNotFoundError", "Message": "none"}},
                "GetBucketEncryption",
            )
        return {
            "ServerSideEncryptionConfiguration": {
                "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": self.sse_algorithm}}]
            }
        }

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("put_object", {"Bucket": kwargs["Bucket"], "Key": kwargs["Key"]}))
        body = kwargs["Body"]
        raw = body.read() if hasattr(body, "read") else bytes(body)
        self.objects[(kwargs["Bucket"], kwargs["Key"])] = raw
        return {"ETag": '"stub-etag"'}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("get_object", {"Bucket": kwargs["Bucket"], "Key": kwargs["Key"]}))
        raw = self.objects[(kwargs["Bucket"], kwargs["Key"])]
        return {"Body": io.BytesIO(raw)}

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("delete_object", {"Bucket": kwargs["Bucket"], "Key": kwargs["Key"]}))
        self.objects.pop((kwargs["Bucket"], kwargs["Key"]), None)
        return {}


def _qnap_cfg(**overrides: Any) -> StorageEndpointConfig:
    base: dict[str, Any] = {
        "location_code": "goliath-qnap-longterm",
        "vendor": "qnap",
        "endpoint_url": "https://qnap-mock.local:9000",
        "bucket": "goliath-omics-raw-phi",
        "region": "us-east-1",
        "addressing_style": "path",
        "data_classification": "phi",
        "require_client_side_encryption": True,
        "key_provider_ref": "openbao-transit-primary",
    }
    base.update(overrides)
    return StorageEndpointConfig(**base)


def test_qnap_policy_validation_rules(tmp_path: Path) -> None:
    cfg = _qnap_cfg()
    validate_endpoint_policy(cfg)
    assert is_qnap_endpoint(vendor=cfg.vendor, endpoint_url=cfg.endpoint_url)
    assert study_object_prefix(cfg, "STU01") == "STU01/"

    # Non-HTTPS rejected
    with pytest.raises(StorageEndpointPolicyError, match="https://"):
        validate_endpoint_policy(_qnap_cfg(endpoint_url="http://qnap-mock.local:9000"))

    # Virtual-host addressing rejected for QNAP
    with pytest.raises(StorageEndpointPolicyError, match="addressing_style='path'"):
        validate_endpoint_policy(_qnap_cfg(addressing_style="virtual"))

    # PHI endpoint without client-side encryption rejected
    with pytest.raises(PhiEndpointEncryptionRequiredError):
        validate_endpoint_policy(_qnap_cfg(require_client_side_encryption=False))

    # PHI endpoint without key_provider_ref rejected
    with pytest.raises(PhiEndpointEncryptionRequiredError):
        validate_endpoint_policy(_qnap_cfg(key_provider_ref=None))

    # Secret value pasted instead of env-var name rejected
    with pytest.raises(StorageEndpointPolicyError, match="environment variable name"):
        validate_endpoint_policy(_qnap_cfg(access_key_env_var="AKIA-not-a-valid-env-name"))

    # Study code traversal rejected
    with pytest.raises(StorageEndpointPolicyError, match="Invalid study_code"):
        study_object_prefix(cfg, "../etc")

    # Custom CA bundle resolution
    ca_file = tmp_path / "qnap-ca.pem"
    ca_file.write_text("-----BEGIN CERTIFICATE-----\nSYNTHETIC\n-----END CERTIFICATE-----\n", encoding="utf-8")
    assert resolve_ca_bundle_path(cfg, env={"QNAP_S3_CA_BUNDLE": str(ca_file)}) == str(ca_file)
    with pytest.raises(StorageEndpointPolicyError, match="not found"):
        resolve_ca_bundle_path(cfg, env={"QNAP_S3_CA_BUNDLE": str(tmp_path / "missing.pem")})


def test_credential_resolution_by_name_env_and_secret_file(tmp_path: Path) -> None:
    cfg = _qnap_cfg()

    # Absent
    st_absent = check_credential_presence_by_name(cfg, env={})
    assert not st_absent.present
    assert st_absent.source == "missing"

    # Env vars by name
    env_vars = {
        "QNAP_S3_ACCESS_KEY_ID": "SYNTH_AK_ENV_001",
        "QNAP_S3_SECRET_ACCESS_KEY": "SYNTH_SK_ENV_999",
    }
    st_env = check_credential_presence_by_name(cfg, env=env_vars)
    assert st_env.present
    assert st_env.source == "env"
    # Status dataclass must never hold secret values
    assert "SYNTH_AK_ENV_001" not in repr(st_env)
    assert "SYNTH_SK_ENV_999" not in repr(st_env)

    creds = resolve_env_credentials_by_name(cfg, env=env_vars)
    assert creds["accessKeyId"] == "SYNTH_AK_ENV_001"
    assert creds["secretAccessKey"] == "SYNTH_SK_ENV_999"

    # Secret JSON file by env-var name
    secret_file = tmp_path / "qnap_creds.json"
    secret_file.write_text(
        json.dumps({"access_key_id": "SYNTH_AK_FILE_002", "secret_access_key": "SYNTH_SK_FILE_888"}),
        encoding="utf-8",
    )
    st_file = check_credential_presence_by_name(cfg, env={"QNAP_S3_CREDENTIALS_FILE": str(secret_file)})
    assert st_file.present
    assert st_file.source == "file"
    creds_file = resolve_env_credentials_by_name(cfg, env={"QNAP_S3_CREDENTIALS_FILE": str(secret_file)})
    assert creds_file["accessKeyId"] == "SYNTH_AK_FILE_002"
    assert creds_file["secretAccessKey"] == "SYNTH_SK_FILE_888"


def test_build_s3_client_uses_path_style_and_tls_for_qnap(tmp_path: Path) -> None:
    ca_file = tmp_path / "custom-ca.pem"
    ca_file.write_text("SYNTHETIC-CA", encoding="utf-8")

    captured: dict[str, Any] = {}

    def _fake_boto3_client(service: str, **kwargs: Any) -> str:
        captured["service"] = service
        captured.update(kwargs)
        return "stub-client"

    with patch.object(boto3, "client", side_effect=_fake_boto3_client):
        res = build_s3_client(
            credentials={"authMode": "explicit_keys", "accessKeyId": "SYNTH_AK", "secretAccessKey": "SYNTH_SK"},
            region="us-east-1",
            endpoint_url="https://nas.myqnapcloud.com:9000",
            ca_bundle=str(ca_file),
        )
    assert res == "stub-client"
    assert captured["service"] == "s3"
    assert captured["verify"] == str(ca_file)
    assert captured["config"].s3 == {"addressing_style": "path"}


def test_archive_sample_fails_closed_for_phi_endpoint_without_key_session(tmp_path: Path) -> None:
    fq = tmp_path / "sample.fastq"
    fq.write_bytes(b"@READ_1\nACGTACGTACGT\n+\nIIIIIIIIIIII\n")
    cfg = _qnap_cfg()
    dest = S3SampleDestination(
        bucket=cfg.bucket,
        prefix="STU01/SAM01",
        region=cfg.region,
        endpointUrl=cfg.endpoint_url,
        credentials={"authMode": "explicit_keys", "accessKeyId": "SYNTH_AK", "secretAccessKey": "SYNTH_SK"},
    )

    with pytest.raises(PhiEndpointEncryptionRequiredError):
        assert_phi_endpoint_encrypted(cfg, key_session=None)

    with pytest.raises(PhiEndpointEncryptionRequiredError):
        archive_sample(
            sample_dir=tmp_path,
            sample_id="SAM01",
            sample_destination=dest,
            deid_mode=False,
            endpoint_policy=cfg,
            key_session=None,
            storage_endpoint_name=cfg.location_code,
        )


def test_archive_sample_succeeds_for_phi_endpoint_with_key_session(tmp_path: Path) -> None:
    fq = tmp_path / "sample.fastq"
    fq.write_bytes(b"@READ_1\nACGTACGTACGT\n+\nIIIIIIIIIIII\n")
    cfg = _qnap_cfg()
    dest = S3SampleDestination(
        bucket=cfg.bucket,
        prefix="STU01/SAM01",
        region=cfg.region,
        endpointUrl=cfg.endpoint_url,
        credentials={"authMode": "explicit_keys", "accessKeyId": "SYNTH_AK", "secretAccessKey": "SYNTH_SK"},
    )
    now_utc = datetime.now(timezone.utc)
    det = DeidentificationDetermination(
        determination_id=1,
        study_id=101,
        basis="expert_determination",
        covered_file_kinds=("fastq", "h5", "qc_json", "manifest", "matrix"),
        determined_at_utc=now_utc - timedelta(days=1),
        review_due_at_utc=now_utc + timedelta(days=365),
        document_sha256="a" * 64,
        conditions="",
        status="active",
    )
    uploaded: dict[str, bytes] = {}

    class _FakeUploadClient:
        def upload_file(self, filename: str, bucket: str, key: str, ExtraArgs: Any = None, **_: Any) -> None:
            uploaded[f"{bucket}/{key}"] = Path(filename).read_bytes()

    with LocalDevStorageKeySession(env={"GOLIATH_ENV": "development"}) as ks:
        with patch("methyl_worker.sample_archive.build_s3_client", return_value=_FakeUploadClient()):
            res = archive_sample(
                sample_dir=tmp_path,
                sample_id="SAM01",
                sample_destination=dest,
                deid_mode=True,
                study_id=101,
                study_code="STU01",
                subject_code=generate_coded_id("PAT"),
                determination=det,
                endpoint_policy=cfg,
                key_session=ks,
                storage_endpoint_name=cfg.location_code,
            )

    assert res["sampleArchived"] is True
    fq_keys = [k for k in uploaded if k.endswith(".fastq")]
    assert len(fq_keys) == 1
    stored_bytes = uploaded[fq_keys[0]]
    assert stored_bytes.startswith(MAGIC)
    assert b"ACGTACGTACGT" not in stored_bytes


def test_verify_script_dry_run_is_strictly_readonly_and_never_leaks_secrets() -> None:
    cfg = _qnap_cfg()
    stub = _StubS3Client(object_lock_error="ObjectLockConfigurationNotFoundError")
    env = {
        "QNAP_S3_ACCESS_KEY_ID": "SUPER_SECRET_AK_VALUE_12345",
        "QNAP_S3_SECRET_ACCESS_KEY": "SUPER_SECRET_SK_VALUE_67890",
    }

    report = verify_mod.verify_storage_endpoint(
        cfg,
        study_code="STU01",
        write_probe=False,
        s3_client=stub,
        env=env,
    )
    assert report["ok"] is True
    assert report["mode"] == "dry-run-readonly"
    assert report["capabilities"]["head_bucket"] == "ok"
    assert report["capabilities"]["versioning"] == "Enabled"
    assert report["capabilities"]["object_lock"] == "unavailable:ObjectLockConfigurationNotFoundError"
    assert report["capabilities"]["sse"] == "AES256"
    assert report["write_probe"]["executed"] is False

    # Strictly read-only: no put_object or delete_object calls!
    call_names = [name for name, _ in stub.calls]
    assert "put_object" not in call_names
    assert "delete_object" not in call_names

    serialized = json.dumps(report)
    assert "SUPER_SECRET_AK_VALUE_12345" not in serialized
    assert "SUPER_SECRET_SK_VALUE_67890" not in serialized


def test_verify_script_write_probe_encrypts_and_deletes_only_probe_object() -> None:
    cfg = _qnap_cfg()
    stub = _StubS3Client()
    # Pre-existing object in the bucket must remain untouched
    stub.objects[(cfg.bucket, "STU01/existing.fastq")] = b"existing-ciphertext"
    env = {
        "GOLIATH_ENV": "development",
        "QNAP_S3_ACCESS_KEY_ID": "SYNTH_AK_PROBE",
        "QNAP_S3_SECRET_ACCESS_KEY": "SYNTH_SK_PROBE",
    }

    with LocalDevStorageKeySession(env=env) as ks:
        report = verify_mod.verify_storage_endpoint(
            cfg,
            study_code="STU01",
            probe_prefix="_goliath_verify_probe",
            write_probe=True,
            key_session=ks,
            s3_client=stub,
            env=env,
        )

    assert report["ok"] is True
    assert report["mode"] == "write-probe"
    wp = report["write_probe"]
    assert wp["executed"] is True
    assert wp["ciphertext_verified"] is True
    assert wp["roundtrip_verified"] is True
    assert wp["cleaned_up"] is True
    assert wp["probe_key"].startswith("_goliath_verify_probe/STU01/")

    # Probe object deleted; pre-existing object still intact
    assert (cfg.bucket, wp["probe_key"]) not in stub.objects
    assert stub.objects[(cfg.bucket, "STU01/existing.fastq")] == b"existing-ciphertext"

    delete_calls = [args for name, args in stub.calls if name == "delete_object"]
    assert delete_calls == [{"Bucket": cfg.bucket, "Key": wp["probe_key"]}]

    serialized = json.dumps(report)
    assert "SYNTH_AK_PROBE" not in serialized
    assert "SYNTH_SK_PROBE" not in serialized


def test_verify_script_missing_credentials_returns_error_without_s3_call() -> None:
    cfg = _qnap_cfg()
    called = False

    def _fail_factory(**_: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("S3 client factory should not be called when credentials are missing")

    report = verify_mod.verify_storage_endpoint(
        cfg,
        write_probe=False,
        s3_client_factory=_fail_factory,
        env={},
    )
    assert report["ok"] is False
    assert report["error"] == "credentials_missing"
    assert report["credentials"]["present"] is False
    assert not called


def test_dual_bucket_routing_guard_separates_phi_and_non_phi() -> None:
    non_phi_cfg = StorageEndpointConfig(
        location_code="goliath-qnap-genomes",
        vendor="myqnapcloud",
        endpoint_url="https://s3.us-east-1.myqnapcloud.io",
        bucket=DEFAULT_NON_PHI_BUCKET,
        addressing_style="path",
        data_classification="non_phi",
        require_client_side_encryption=False,
        key_provider_ref=None,
    )
    phi_cfg = StorageEndpointConfig(
        location_code="goliath-qnap-phi",
        vendor="myqnapcloud",
        endpoint_url="https://s3.us-east-1.myqnapcloud.io",
        bucket=DEFAULT_PHI_BUCKET,
        addressing_style="path",
        data_classification="phi",
        require_client_side_encryption=True,
        key_provider_ref="openbao",
    )

    assert_bucket_classification_routing(phi_cfg, payload_class="phi_sample", real_data=True)
    assert_bucket_classification_routing(non_phi_cfg, payload_class="non_phi_asset", real_data=True)

    with pytest.raises(PhiBucketRoutingError, match="goliath-omics-phi"):
        assert_bucket_classification_routing(non_phi_cfg, payload_class="phi_sample", real_data=True)
    with pytest.raises(PhiBucketRoutingError, match="goliath-omics"):
        assert_bucket_classification_routing(phi_cfg, payload_class="non_phi_asset", real_data=True)


def test_goliath_prod_example_is_passwordless_and_splits_phi_bucket() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    prod = json.loads((repo_root / "deploy" / "targets" / "goliath-prod.example.json").read_text(encoding="utf-8"))
    assert prod["real_data"] is True
    assert prod["gateway"]["db_login"] == "openbao_issued"
    assert prod["openbao"]["vm_name"] == "goliath-openbao-1"
    assert prod["openbao"]["addr"].startswith("https://")
    assert prod["openbao"]["require_issued_db_login"] is True
    assert "password" not in prod["database"]
    assert "password" not in prod["database"]["gateway_role"]
    assert "password" not in prod["database"]["portal_role"]
    assert prod["long_term_storage"]["bucket"] == "goliath-omics"
    assert prod["long_term_storage"]["data_classification"] == "non_phi"
    assert prod["phi_storage"]["bucket"] == "goliath-omics-phi"
    assert prod["phi_storage"]["data_classification"] == "phi"
    assert prod["phi_storage"]["require_client_side_encryption"] is True
    assert prod["phi_storage"]["key_provider_ref"] == "openbao"
