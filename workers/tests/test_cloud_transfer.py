"""Tests for hardened cloud transfer + storage credential refs."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from methyl_domain.storage_encryption import (
    MAGIC,
    LeaseBoundStorageKeySession,
    PlaintextWorkMountError,
    StorageEncryptionTamperError,
    StorageKeyDestroyedError,
    StorageKeyLeaseError,
    decrypt_file_streaming,
    encrypt_file_streaming,
    is_encrypted_storage_object,
)
from methyl_domain.storage_secrets import (
    ScopedStorageGrant,
    StorageGrantExpiredError,
    StorageGrantRequiredError,
    StorageGrantScopeError,
    apply_node_credential_cache,
    read_node_credential_cache,
    request_short_lived_storage_grant,
    resolve_secret_payload,
    write_encrypted_secret_file,
    write_node_credential_cache,
)
from methyl_domain.storage_transfer_config import StorageTransferStepConfig
from methyl_worker.cloud_transfer import (
    TransferSettings,
    azure_upload_blob,
    download_to_path_safe,
    file_sha256_hex,
    s3_upload_file,
    should_skip_s3_upload,
)


def test_storage_transfer_config_defaults_none() -> None:
    cfg = StorageTransferStepConfig()
    assert cfg.max_concurrency is None
    assert cfg.multipart_chunksize_mb is None


def test_transfer_settings_from_mapping() -> None:
    settings = TransferSettings.from_config(
        {"max_concurrency": 8, "multipart_chunksize_mb": 16}
    )
    assert settings.max_concurrency == 8
    assert settings.multipart_chunksize_mb == 16


def test_download_to_path_safe_atomic(tmp_path: Path) -> None:
    target = tmp_path / "out.bin"

    def write(partial: Path) -> None:
        partial.write_bytes(b"ok")

    download_to_path_safe(write, target)
    assert target.read_bytes() == b"ok"
    assert not list(tmp_path.glob("*.partial"))


def test_should_skip_s3_multipart_etag_without_checksum_does_not_skip(
    tmp_path: Path,
) -> None:
    local = tmp_path / "f.bin"
    local.write_bytes(b"abcdef")
    client = MagicMock()
    client.head_object.return_value = {
        "ContentLength": 6,
        "ETag": '"abc123-3"',  # multipart style
    }
    assert should_skip_s3_upload(client, bucket="b", key="k", local=local) is False


def test_should_skip_s3_md5_etag_only_does_not_skip(tmp_path: Path) -> None:
    """HIPAA S5: MD5 / single-part ETag is never trusted for upload skip."""
    local = tmp_path / "f.bin"
    payload = b"abcdef"
    local.write_bytes(payload)
    etag = hashlib.md5(payload).hexdigest()
    client = MagicMock()
    client.head_object.return_value = {
        "ContentLength": len(payload),
        "ETag": f'"{etag}"',
    }
    assert should_skip_s3_upload(client, bucket="b", key="k", local=local) is False


def test_should_skip_s3_matches_sha256_checksum_header(tmp_path: Path) -> None:
    local = tmp_path / "f.bin"
    payload = b"sha256-header-payload"
    local.write_bytes(payload)
    sha_b64 = base64.b64encode(hashlib.sha256(payload).digest()).decode("ascii")
    client = MagicMock()
    client.head_object.return_value = {
        "ContentLength": len(payload),
        "ETag": '"deadbeef-4"',
        "ChecksumSHA256": sha_b64,
    }
    assert should_skip_s3_upload(client, bucket="b", key="k", local=local) is True


def test_encrypted_file_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "cred.encrypted"
    payload = json.dumps(
        {
            "authMode": "explicit_keys",
            "accessKeyId": "AKIATEST",
            "secretAccessKey": "secret",
        }
    )
    write_encrypted_secret_file(path, payload)
    resolved = resolve_secret_payload(
        {"authMode": "encrypted_file", "path": str(path)}
    )
    assert resolved["authMode"] == "explicit_keys"
    assert resolved["accessKeyId"] == "AKIATEST"
    assert resolved["secretAccessKey"] == "secret"


def test_resolve_vault_ref_mocked() -> None:
    secret = json.dumps(
        {
            "authMode": "explicit_keys",
            "accessKeyId": "AKIA",
            "secretAccessKey": "sec",
        }
    )
    with patch(
        "methyl_domain.storage_secrets.read_key_vault_secret", return_value=secret
    ):
        resolved = resolve_secret_payload(
            {
                "authMode": "azure_key_vault",
                "vaultUrl": "https://kv.vault.azure.net/",
                "secretName": "myqnap-keys",
            }
        )
    assert resolved["accessKeyId"] == "AKIA"


def test_connection_string_with_port_not_parsed_as_s3_keys() -> None:
    """Azure CS with host:port must not hit accessKeyId:secret colon split."""
    from methyl_domain.storage_secrets import _payload_from_vault_or_file_value

    raw = (
        "DefaultEndpointsProtocol=https;AccountName=acct;"
        "AccountKey=abc/+/=;BlobEndpoint=https://host:8443/account;"
    )
    resolved = _payload_from_vault_or_file_value(raw, {"authMode": "azure_key_vault"})
    assert resolved["authMode"] == "connection_string"
    assert resolved["connectionString"] == raw
    assert "accessKeyId" not in resolved


def test_plain_s3_access_key_pair_still_parsed() -> None:
    from methyl_domain.storage_secrets import _payload_from_vault_or_file_value

    resolved = _payload_from_vault_or_file_value(
        "AKIATEST:secret/with+chars=",
        {"authMode": "azure_key_vault"},
    )
    assert resolved == {
        "authMode": "explicit_keys",
        "accessKeyId": "AKIATEST",
        "secretAccessKey": "secret/with+chars=",
    }


def test_s3_transfer_config_uses_resolved_knobs() -> None:
    from methyl_worker.cloud_transfer import _s3_transfer_config

    settings = TransferSettings.from_config(
        {"max_concurrency": 12, "multipart_chunksize_mb": 8, "multipart_threshold_mb": 16}
    )
    cfg = _s3_transfer_config(settings)
    assert cfg.max_concurrency == 12
    assert cfg.multipart_chunksize == 8 * 1024 * 1024
    assert cfg.multipart_threshold == 16 * 1024 * 1024


def test_azure_download_passes_max_concurrency(tmp_path: Path) -> None:
    from methyl_worker.cloud_transfer import azure_download_blob

    target = tmp_path / "blob.bin"
    downloader = MagicMock()
    downloader.readinto.side_effect = lambda handle: handle.write(b"data") or 4
    blob = MagicMock()
    blob.download_blob.return_value = downloader

    azure_download_blob(
        blob, target, settings=TransferSettings(max_concurrency=6)
    )
    blob.download_blob.assert_called_once_with(max_concurrency=6)
    assert target.read_bytes() == b"data"


def test_should_skip_s3_multipart_with_metadata_sha256(tmp_path: Path) -> None:
    local = tmp_path / "f.bin"
    payload = b"multipart-payload"
    local.write_bytes(payload)
    sha = hashlib.sha256(payload).hexdigest()
    client = MagicMock()
    client.head_object.return_value = {
        "ContentLength": len(payload),
        "ETag": '"deadbeef-4"',
        "Metadata": {"content-sha256": sha},
    }
    assert should_skip_s3_upload(client, bucket="b", key="k", local=local) is True

    # Tampered/mismatched SHA-256 must NOT skip.
    client.head_object.return_value["Metadata"]["content-sha256"] = "0" * 64
    assert should_skip_s3_upload(client, bucket="b", key="k", local=local) is False

    # MD5-only metadata must NOT skip under S5.
    client.head_object.return_value["Metadata"] = {"md5": hashlib.md5(payload).hexdigest()}
    assert should_skip_s3_upload(client, bucket="b", key="k", local=local) is False


def test_node_credential_cache_updates_on_hash_change(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("METHYL_STORAGE_CREDENTIAL_PASSWORD", "test-wrap-key")
    monkeypatch.delenv("METHYL_WORK_ROOT", raising=False)
    cache_dir = tmp_path / "cred-cache"
    creds_v1 = {
        "authMode": "explicit_keys",
        "accessKeyId": "AKIA1",
        "secretAccessKey": "sec1",
        "credentialName": "lab-aws-keys",
        "contentHash": "hash-one",
    }
    apply_node_credential_cache(creds_v1, cache_dir=cache_dir)
    cached = read_node_credential_cache("lab-aws-keys", cache_dir=cache_dir)
    assert cached is not None
    assert cached[0] == "hash-one"
    assert cached[1]["accessKeyId"] == "AKIA1"

    creds_v2 = {**creds_v1, "accessKeyId": "AKIA2", "contentHash": "hash-two"}
    apply_node_credential_cache(creds_v2, cache_dir=cache_dir)
    cached2 = read_node_credential_cache("lab-aws-keys", cache_dir=cache_dir)
    assert cached2 is not None
    assert cached2[0] == "hash-two"
    assert cached2[1]["accessKeyId"] == "AKIA2"


def test_node_credential_cache_refuses_shared_work(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("METHYL_STORAGE_CREDENTIAL_PASSWORD", "test-wrap-key")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("METHYL_WORK_ROOT", str(work))
    with pytest.raises(RuntimeError, match="shared work root"):
        write_node_credential_cache(
            "x",
            "h",
            {"authMode": "explicit_keys", "accessKeyId": "a", "secretAccessKey": "b"},
            cache_dir=work / "secrets",
        )


def test_resolve_secret_payload_refreshes_cache(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("METHYL_STORAGE_CREDENTIAL_PASSWORD", "test-wrap-key")
    cache_dir = tmp_path / "c"
    monkeypatch.setattr(
        "methyl_domain.storage_secrets.DEFAULT_NODE_CACHE_DIR",
        cache_dir,
    )
    resolved = resolve_secret_payload(
        {
            "authMode": "explicit_keys",
            "accessKeyId": "AKIA",
            "secretAccessKey": "sec",
            "credentialName": "goliath-archive-keys",
            "contentHash": "deadbeef",
        }
    )
    assert resolved["accessKeyId"] == "AKIA"


    assert read_node_credential_cache("goliath-archive-keys", cache_dir=cache_dir)[0] == "deadbeef"


def test_credential_ref_fails_closed_without_grant_broker() -> None:
    with pytest.raises(StorageGrantRequiredError, match="POST /v1/workers/storage/credentials"):
        resolve_secret_payload(
            {
                "authMode": "credential_ref",
                "auditRequired": True,
                "credentialName": "b2",
            }
        )


def test_scoped_storage_grant_expiry_and_key_scope(tmp_path: Path) -> None:
    uuid_key = "STU1/a1b2c3d4-e5f6-4a7b-8c9d-e0f1a2b3c4d5.fastq.gz"
    other_key = "STU1/b2c3d4e5-f6a7-4b8c-9d0e-f1a2b3c4d5e6.fastq.gz"
    base_time = datetime(2026, 12, 12, 18, 0, 0, tzinfo=timezone.utc)

    broker_client = MagicMock()
    broker_client.request_storage_credentials.return_value = {
        "storage_endpoint_name": "goliath-b2-new-data",
        "provider": "s3",
        "bucket_or_container": "goliath-omics",
        "object_prefix": "STU1/",
        "credentials": {
            "access_key_id": "TEMP_AKIA",
            "secret_access_key": "TEMP_SECRET",
            "session_token": "TEMP_TOKEN",
        },
        "lease_duration_seconds": 120,
        "correlation_id": "corr-s3-ab1c",
        "audit_id": 77,
    }
    grant = request_short_lived_storage_grant(
        broker_client,
        worker_id=9,
        identity_token="tok-abc",
        storage_endpoint_name="goliath-b2-new-data",
        node_execution_id=42,
        allowed_object_keys=[uuid_key],
        now=base_time,
    )
    assert isinstance(grant, ScopedStorageGrant)
    assert grant.correlation_id == "corr-s3-ab1c"

    resolved = resolve_secret_payload(
        {"authMode": "credential_ref", "storageEndpointName": "goliath-b2-new-data"},
        grant=grant,
        object_key=uuid_key,
        now=base_time + timedelta(seconds=60),
    )
    assert resolved["authMode"] == "explicit_keys"
    assert resolved["accessKeyId"] == "TEMP_AKIA"
    assert resolved["sessionToken"] == "TEMP_TOKEN"

    # Unusable outside its scoped UUID key.
    with pytest.raises(StorageGrantScopeError):
        resolve_secret_payload(
            {"authMode": "credential_ref", "storageEndpointName": "goliath-b2-new-data"},
            grant=grant,
            object_key=other_key,
            now=base_time + timedelta(seconds=60),
        )

    # Unusable at or after expiry.
    with pytest.raises(StorageGrantExpiredError):
        resolve_secret_payload(
            {"authMode": "credential_ref", "storageEndpointName": "goliath-b2-new-data"},
            grant=grant,
            object_key=uuid_key,
            now=base_time + timedelta(seconds=120),
        )

    # Never written to node-local credential cache.
    cache_dir = tmp_path / "cred-cache"
    apply_node_credential_cache(
        {
            "authMode": "credential_ref",
            "credentialName": "goliath-b2-new-data",
            "contentHash": "abc123",
        },
        cache_dir=cache_dir,
    )
    assert read_node_credential_cache("goliath-b2-new-data", cache_dir=cache_dir) is None


def test_s5_s3_and_azure_upload_sha256_and_object_lock(tmp_path: Path) -> None:
    local = tmp_path / "sample.fastq.gz"
    local.write_bytes(b"@r1\nACGT\n+\nIIII\n")
    expected_sha = file_sha256_hex(local)
    retain_until = datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    s3 = MagicMock()
    got_sha = s3_upload_file(
        s3,
        bucket="goliath-omics",
        key="STU1/a1b2c3d4-e5f6-4a7b-8c9d-e0f1a2b3c4d5.fastq.gz",
        local=local,
        supports_object_lock=True,
        object_lock_mode="COMPLIANCE",
        locked_until_utc=retain_until,
    )
    assert got_sha == expected_sha
    extra = s3.upload_file.call_args.kwargs["ExtraArgs"]
    assert extra["Metadata"]["content-sha256"] == expected_sha
    assert extra["ChecksumAlgorithm"] == "SHA256"
    assert extra["ObjectLockMode"] == "COMPLIANCE"
    assert extra["ObjectLockRetainUntilDate"] == retain_until

    blob = MagicMock()
    got_az_sha = azure_upload_blob(
        blob,
        local,
        supports_object_lock=True,
        locked_until_utc=retain_until + timedelta(days=30),
    )
    assert got_az_sha == expected_sha
    az_kwargs = blob.upload_blob.call_args.kwargs
    assert az_kwargs["metadata"]["content-sha256"] == expected_sha
    assert "content_settings" not in az_kwargs
    assert az_kwargs["immutability_policy"]["expiry_time"] == retain_until + timedelta(days=30)


def test_s4_streaming_chunked_aes256_gcm_roundtrip_tamper_and_work_guard(tmp_path: Path) -> None:
    plain = tmp_path / "reads.fastq"
    payload = (b"@r1\nACGTACGTACGTACGT\n+\nIIIIIIIIIIIIIIII\n") * 200
    plain.write_bytes(payload)
    ct_file = tmp_path / "reads.fastq.enc"
    dec_file = tmp_path / "reads.dec.fastq"
    key = b"\x11" * 32
    obj_key = "STU1/a1b2c3d4-e5f6-4a7b-8c9d-e0f1a2b3c4d5.fastq"

    enc = encrypt_file_streaming(
        plain,
        ct_file,
        data_key=key,
        data_key_id="11111111-2222-4333-8444-555555555555",
        storage_endpoint_name="goliath-b2-new-data",
        object_key=obj_key,
        subject_code="SUBJ-AB1C",
        chunk_size=1024,
    )
    assert enc.chunk_count > 3
    assert enc.plaintext_sha256 != enc.ciphertext_sha256
    assert is_encrypted_storage_object(ct_file)
    ct_bytes = ct_file.read_bytes()
    assert ct_bytes.startswith(MAGIC)
    assert b"ACGTACGTACGTACGT" not in ct_bytes

    dec = decrypt_file_streaming(
        ct_file,
        dec_file,
        data_key=key,
        expected_storage_endpoint_name="goliath-b2-new-data",
        expected_object_key=obj_key,
        expected_data_key_id="11111111-2222-4333-8444-555555555555",
        expected_ciphertext_sha256=enc.ciphertext_sha256,
        expected_plaintext_sha256=enc.plaintext_sha256,
    )
    assert dec_file.read_bytes() == payload
    assert dec.plaintext_sha256 == enc.plaintext_sha256
    assert dec.ciphertext_sha256 == enc.ciphertext_sha256

    # Bit-flip tamper detection
    tampered = tmp_path / "tampered.enc"
    mut = bytearray(ct_bytes)
    mut[-10] ^= 0xFF
    tampered.write_bytes(bytes(mut))
    with pytest.raises(StorageEncryptionTamperError):
        decrypt_file_streaming(
            tampered,
            tmp_path / "bad.fastq",
            data_key=key,
            expected_storage_endpoint_name="goliath-b2-new-data",
            expected_object_key=obj_key,
        )

    # Truncation detection
    truncated = tmp_path / "truncated.enc"
    truncated.write_bytes(ct_bytes[:-50])
    with pytest.raises(StorageEncryptionTamperError):
        decrypt_file_streaming(
            truncated,
            tmp_path / "trunc.fastq",
            data_key=key,
            expected_storage_endpoint_name="goliath-b2-new-data",
            expected_object_key=obj_key,
        )

    # Plaintext never written to shared /work mount
    fake_work = tmp_path / "work"
    fake_work.mkdir()
    with pytest.raises(PlaintextWorkMountError):
        decrypt_file_streaming(
            ct_file,
            fake_work / "samples" / "reads.fastq",
            data_key=key,
            expected_storage_endpoint_name="goliath-b2-new-data",
            expected_object_key=obj_key,
            work_root=fake_work,
        )

    # LeaseBoundStorageKeySession: zeroes keys & deletes scratch on exit, translates destroyed/lease errors
    fake_client = MagicMock()
    exp_iso = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    fake_client.issue_storage_data_key.return_value = {
        "data_key_id": "22222222-3333-4444-8555-666666666666",
        "data_key_b64": base64.b64encode(key).decode("ascii"),
        "lease_expires_at_utc": exp_iso,
        "subject_ref": "SUBJ-AB1C",
    }
    scratch_file = tmp_path / "local-scratch" / "tmp.fastq"
    scratch_file.parent.mkdir()
    scratch_file.write_bytes(b"scratch")
    with LeaseBoundStorageKeySession(
        client=fake_client,
        worker_id=7,
        identity_token="tok-ab1c",
        node_execution_id=101,
        work_root=fake_work,
    ) as ks:
        dk_id, raw_k = ks.issue_key(
            storage_endpoint_name="goliath-b2-new-data",
            object_key=obj_key,
            subject_code="SUBJ-AB1C",
        )
        assert raw_k == key
        ks.track_scratch(scratch_file)
        held_buf = ks._keys[dk_id].key_buf
        # Expired lease refuses active key retrieval
        with pytest.raises(StorageKeyLeaseError):
            ks.get_active_key(dk_id, now=datetime.now(timezone.utc) + timedelta(hours=1))
        # Destroyed key translates to StorageKeyDestroyedError
        fake_client.release_storage_data_key.side_effect = RuntimeError("HTTP 410 DATA_KEY_DESTROYED")
        with pytest.raises(StorageKeyDestroyedError):
            ks.release_key(
                data_key_id=dk_id,
                storage_endpoint_name="goliath-b2-new-data",
                object_key=obj_key,
            )
    assert all(b == 0 for b in held_buf)
    assert not scratch_file.exists()


def test_storage_endpoints_enforce_tls_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from methyl_domain.platform_storage import normalize_s3_endpoint_url
    from methyl_worker.cloud_transfer import (
        _resolve_storage_verify,
        _validate_azure_connection_string_tls,
    )

    monkeypatch.delenv("GOLIATH_ALLOW_INSECURE_LOOPBACK_API", raising=False)
    assert normalize_s3_endpoint_url("s3.us-east-005.backblazeb2.com") == "https://s3.us-east-005.backblazeb2.com"
    assert normalize_s3_endpoint_url("https://s3.example.com") == "https://s3.example.com"

    with pytest.raises(ValueError, match="Refusing non-HTTPS"):
        normalize_s3_endpoint_url("http://s3.example.com")

    with pytest.raises(ValueError, match="GOLIATH_ALLOW_INSECURE_LOOPBACK_API=1"):
        normalize_s3_endpoint_url("http://127.0.0.1:9000")

    monkeypatch.setenv("GOLIATH_ALLOW_INSECURE_LOOPBACK_API", "1")
    assert normalize_s3_endpoint_url("http://127.0.0.1:9000") == "http://127.0.0.1:9000"
    with pytest.raises(ValueError, match="Refusing non-HTTPS"):
        normalize_s3_endpoint_url("http://s3.example.com")

    with pytest.raises(ValueError, match="Refusing non-HTTPS Azure"):
        _validate_azure_connection_string_tls("DefaultEndpointsProtocol=http;AccountName=a;AccountKey=k")
    _validate_azure_connection_string_tls("DefaultEndpointsProtocol=https;AccountName=a;AccountKey=k")

    assert _resolve_storage_verify(None) is True
    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n", encoding="utf-8")
    assert _resolve_storage_verify(ca) == str(ca)
    with pytest.raises(ValueError, match="Storage CA bundle file not found"):
        _resolve_storage_verify(tmp_path / "missing.pem")
