"""Tests for sample.archive_sample."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import h5py
import pytest

from methyl_domain.deid_export import DeidentificationDetermination, GateLedger
from methyl_domain.sample_storage import SampleDestinationLocation
from methyl_domain.storage_encryption import (
    MAGIC,
    LeaseBoundStorageKeySession,
    decrypt_file_streaming,
)
from methyl_domain.storage_secrets import (
    ScopedStorageGrant,
    StorageGrantExpiredError,
    StorageGrantScopeError,
)
from methyl_worker.handlers import execute_task
from methyl_worker.sample_archive import (
    _should_skip_azure,
    archive_from_task_input,
    archive_sample,
    upload_h5_files,
    upload_h5_from_task_input,
)
from pydantic import TypeAdapter

_DEST_ADAPTER = TypeAdapter(SampleDestinationLocation)


def _dest(raw: dict) -> SampleDestinationLocation:
    return _DEST_ADAPTER.validate_python(raw)


def test_archive_sample_full_file_destination(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S1"
    sample_dir.mkdir()
    archive_root = tmp_path / "archive"
    h5 = sample_dir / "1-CG.h5"
    h5.write_bytes(b"h5-data")
    (sample_dir / "S1_1.fastq.gz").write_bytes(b"fq")
    (sample_dir / "S1.extraction_qc.json").write_text("{}", encoding="utf-8")

    dest = _dest({"type": "file", "basePath": str(archive_root), "prefix": "S1/"})
    first = archive_sample(
        sample_dir=sample_dir,
        sample_id="S1",
        sample_destination=dest,
        mode="full",
    )
    assert first["uploadedCount"] >= 2
    assert (archive_root / "S1" / "h5" / "1-CG.h5").read_bytes() == b"h5-data"
    assert (archive_root / "S1" / "fastq" / "S1_1.fastq.gz").is_file()

    second = archive_sample(
        sample_dir=sample_dir,
        sample_id="S1",
        sample_destination=dest,
        mode="full",
    )
    assert second["skippedCount"] >= 1


def test_archive_sample_fastqs_from_sample_root(tmp_path: Path) -> None:
    root = tmp_path / "S1"
    arm = root / "align.linear.parabricks"
    arm.mkdir(parents=True)
    archive_root = tmp_path / "archive"
    (root / "S1_1.fastq.gz").write_bytes(b"fq-root")
    (arm / "1-CG.h5").write_bytes(b"h5-data")
    dest = _dest({"type": "file", "basePath": str(archive_root), "prefix": "S1/"})
    result = archive_sample(
        sample_dir=arm,
        sample_id="S1",
        sample_destination=dest,
        mode="full",
        sample_root=root,
    )
    assert result["uploadedCount"] >= 2
    assert (archive_root / "S1" / "fastq" / "S1_1.fastq.gz").read_bytes() == b"fq-root"
    assert (archive_root / "S1" / "h5" / "1-CG.h5").read_bytes() == b"h5-data"


def test_archive_sample_qc_only(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S1"
    sample_dir.mkdir()
    archive_root = tmp_path / "archive"
    (sample_dir / "S1.json").write_text('{"guardrails": {}}', encoding="utf-8")
    (sample_dir / "S1_1.fastq.gz").write_bytes(b"fq")

    dest = _dest({"type": "file", "basePath": str(archive_root), "prefix": "S1/"})
    result = archive_sample(
        sample_dir=sample_dir,
        sample_id="S1",
        sample_destination=dest,
        mode="qc_only",
        reject_reason="alignment_qc_failed",
    )
    assert result["archiveMode"] == "qc_only"
    assert (archive_root / "S1" / "qc" / "alignment.json").is_file()
    assert not (archive_root / "S1" / "fastq").exists()


def test_archive_sample_handler_h5_only(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S1"
    sample_dir.mkdir()
    archive_root = tmp_path / "archive"
    (sample_dir / "1-CG.h5").write_bytes(b"h5")

    out = execute_task(
        "sample.archive-sample",
        "sample.archive_sample",
        {
            "tool": "SampleArchive",
            "sampleId": "S1",
            "sampleDir": str(sample_dir),
            "h5Destination": {
                "type": "file",
                "basePath": str(archive_root),
                "prefix": "S1/",
            },
            "mode": "full",
            "h5Files": ["1-CG.h5"],
        },
    ).output.model_dump()
    assert out["uploadedCount"] >= 1


def test_archive_sample_skipped_without_sample_destination(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S1"
    sample_dir.mkdir()

    out = execute_task(
        "sample.archive-sample",
        "sample.archive_sample",
        {
            "tool": "SampleArchive",
            "sampleId": "S1",
            "sampleDir": str(sample_dir),
            "mode": "full",
        },
    ).output.model_dump()
    assert out["status"] == "skipped"
    assert out["sampleArchived"] is False
    assert out["archiveSkipped"] is True
    assert out["skipReason"] == "sample_destination_not_configured"
    assert out["missingConfiguration"] == ["sampleDestination"]

    skipped = archive_from_task_input(
        {
            "sampleDir": str(sample_dir),
            "sampleId": "S1",
            "mode": "qc_only",
            "rejectReason": "alignment_qc_failed",
        }
    )
    assert skipped["archiveSkipped"] is True
    assert skipped["missingConfiguration"] == ["sampleDestination"]


def test_upload_h5_from_task_input_requires_sample_destination(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S1"
    sample_dir.mkdir()
    (sample_dir / "1-CG.h5").write_bytes(b"h5")

    with pytest.raises(RuntimeError, match="sample.upload_h5 requires sampleDestination"):
        upload_h5_from_task_input(
            {
                "sampleDir": str(sample_dir),
                "sampleId": "S1",
            }
        )


def test_upload_h5_files_ignores_fastqs(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S1"
    sample_dir.mkdir()
    archive_root = tmp_path / "archive"
    (sample_dir / "1-CG.h5").write_bytes(b"h5")
    (sample_dir / "S1_1.fastq.gz").write_bytes(b"fq" * 1000)

    dest = _dest({"type": "file", "basePath": str(archive_root), "prefix": "S1/"})
    result = upload_h5_files(sample_dir=sample_dir, h5_destination=dest)
    assert result["uploadedCount"] == 1
    assert result["uploadedFiles"] == ["1-CG.h5"]
    assert (archive_root / "S1" / "1-CG.h5").is_file()
    assert not (archive_root / "S1" / "fastq").exists()


def test_upload_h5_s3_skips_unchanged(tmp_path: Path) -> None:
    """HIPAA S5: S3 skip compares SHA-256 checksum/metadata (never MD5/ETag)."""
    sample_dir = tmp_path / "S1"
    sample_dir.mkdir()
    local = sample_dir / "1-CG.h5"
    payload = b"x" * 64
    local.write_bytes(payload)
    sha = hashlib.sha256(payload).hexdigest()

    mock_client = MagicMock()
    mock_client.head_object.return_value = {
        "ContentLength": len(payload),
        "ETag": '"opaque-etag"',
        "Metadata": {"content-sha256": sha},
    }

    with patch("methyl_worker.sample_archive.build_s3_client", return_value=mock_client):
        dest = _dest(
            {
                "type": "s3",
                "bucket": "archive",
                "prefix": "S1/",
                "region": "us-east-1",
                "credentials": {"authMode": "instance_profile"},
            }
        )
        result = upload_h5_files(sample_dir=sample_dir, h5_destination=dest)

    assert result["skippedCount"] == 1
    assert result["uploadedCount"] == 0
    mock_client.upload_file.assert_not_called()


def test_should_skip_azure_matches_sha256_metadata(tmp_path: Path) -> None:
    local = tmp_path / "1-CG.h5"
    payload = b"azure-sha256-payload"
    local.write_bytes(payload)
    sha = hashlib.sha256(payload).hexdigest()

    props = MagicMock(size=len(payload), metadata={"content-sha256": sha})
    blob_client = MagicMock()
    blob_client.get_blob_properties.return_value = props

    assert _should_skip_azure(blob_client, local) is True
    blob_client.upload_blob.assert_not_called()

    # MD5-only or missing SHA-256 metadata must NOT skip under S5.
    props.metadata = {}
    assert _should_skip_azure(blob_client, local) is False


def test_upload_h5_missing_files_raises(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S1"
    sample_dir.mkdir()
    dest = _dest({"type": "file", "basePath": str(tmp_path / "archive"), "prefix": "S1/"})
    with pytest.raises(RuntimeError, match="HDF5 files not found"):
        upload_h5_files(sample_dir=sample_dir, h5_destination=dest, h5_files=["missing.h5"])


def test_s3_s4_s5_archive_and_h5_upload_encrypted_locked_grant_and_audit(tmp_path: Path) -> None:
    """HIPAA S3/S4/S5 end-to-end: credential_ref grant, ciphertext upload, object lock, SHA-256, audit."""
    sample_dir = tmp_path / "SUBJ-AB1C"
    sample_dir.mkdir()
    fq = sample_dir / "SUBJ-AB1C_R1.fastq"
    fq.write_text("@read-header-raw\nACGTACGTACGT\n+\nIIIIIIIIIIII\n", encoding="utf-8")
    qc = sample_dir / "SUBJ-AB1C.extraction_qc.json"
    qc.write_text(json.dumps({"sample_code": "SUBJ-AB1C", "cpg_count": 42}), encoding="utf-8")

    now_utc = datetime.now(timezone.utc)
    retain_until = now_utc + timedelta(days=365)
    det = DeidentificationDetermination(
        determination_id=1,
        study_id=10,
        basis="expert_determination",
        covered_file_kinds=("fastq", "qc_json", "h5", "manifest", "matrix"),
        determined_at_utc=now_utc - timedelta(days=1),
        review_due_at_utc=now_utc + timedelta(days=365),
        document_sha256="a" * 64,
        conditions="",
        status="active",
    )

    uploaded_blobs: dict[str, bytes] = {}
    uploaded_extra: dict[str, dict] = {}
    mock_s3 = MagicMock()
    mock_s3.head_object.side_effect = RuntimeError("404")

    def _capture_upload(local_path: str, _bucket: str, key: str, ExtraArgs=None, Config=None) -> None:
        uploaded_blobs[key] = Path(local_path).read_bytes()
        uploaded_extra[key] = dict(ExtraArgs or {})

    mock_s3.upload_file.side_effect = _capture_upload

    dek = b"\x33" * 32
    dk_id = "44444444-5555-4666-8777-888888888888"
    broker_client = MagicMock()
    broker_client.request_storage_credentials.return_value = {
        "storage_endpoint_name": "goliath-b2-new-data",
        "provider": "s3",
        "bucket_or_container": "goliath-omics",
        "object_prefix": "STU1/",
        "credentials": {
            "access_key_id": "TEMP_KEY",
            "secret_access_key": "TEMP_SEC",
            "session_token": "TEMP_TOK",
        },
        "lease_duration_seconds": 300,
        "correlation_id": "corr-up-ab1c",
        "audit_id": 88,
    }
    broker_client.issue_storage_data_key.return_value = {
        "data_key_id": dk_id,
        "data_key_b64": base64.b64encode(dek).decode("ascii"),
        "lease_expires_at_utc": (now_utc + timedelta(minutes=10)).isoformat().replace("+00:00", "Z"),
        "subject_ref": "SUBJ-AB1C",
    }

    dest = _dest(
        {
            "type": "s3",
            "bucket": "goliath-omics",
            "prefix": "STU1/",
            "endpointUrl": "https://s3.us-east-005.backblazeb2.com",
            "credentials": {
                "authMode": "credential_ref",
                "storageEndpointName": "goliath-b2-new-data",
                "storageLocationRef": "goliath-b2-new-data",
            },
        }
    )

    gate_ledger = GateLedger()
    stored_records: list[dict] = []

    with LeaseBoundStorageKeySession(
        client=broker_client,
        worker_id=7,
        identity_token="tok-ab1c",
        node_execution_id=501,
    ) as ks:
        with patch("methyl_worker.sample_archive.build_s3_client", return_value=mock_s3):
            res = archive_sample(
                sample_dir=sample_dir,
                sample_id="SUBJ-AB1C",
                sample_destination=dest,
                mode="full",
                deid_mode=True,
                study_id=10,
                study_code="STU1",
                subject_code="SUBJ-AB1C",
                determination=det,
                gate_ledger=gate_ledger,
                audit_client=broker_client,
                worker_id=7,
                identity_token="tok-ab1c",
                node_execution_id=501,
                storage_endpoint_name="goliath-b2-new-data",
                supports_object_lock=True,
                object_lock_mode="COMPLIANCE",
                locked_until_utc=retain_until,
                key_session=ks,
                encrypt_chunk_size=1024,
                stored_object_registrar=stored_records.append,
                resolved_config={
                    "storage_transfer": {
                        "multipart_threshold_mb": 8,
                        "multipart_chunksize_mb": 8,
                    }
                },
                now=now_utc,
            )

    assert res["uploadedCount"] == 2
    assert len(stored_records) == 2
    assert len(gate_ledger.records) == 2
    broker_client.request_storage_credentials.assert_called_once()
    assert broker_client.report_storage_access_audit.call_count == 2

    # Every uploaded object is S4 ciphertext, carries object lock + SHA-256, and decrypts cleanly.
    for rec in stored_records:
        key = rec["object_key"]
        raw = uploaded_blobs[key]
        assert raw.startswith(MAGIC)
        assert b"ACGTACGTACGT" not in raw
        assert rec["plaintext_sha256"] != rec["ciphertext_sha256"]
        assert rec["data_key_id"] == dk_id
        assert uploaded_extra[key]["ObjectLockMode"] == "COMPLIANCE"
        assert uploaded_extra[key]["ObjectLockRetainUntilDate"] == retain_until
        assert uploaded_extra[key]["Metadata"]["content-sha256"] == rec["ciphertext_sha256"]

        enc_tmp = tmp_path / "dl.enc"
        dec_tmp = tmp_path / "dl.plain"
        enc_tmp.write_bytes(raw)
        dec = decrypt_file_streaming(
            enc_tmp,
            dec_tmp,
            data_key=dek,
            expected_storage_endpoint_name="goliath-b2-new-data",
            expected_object_key=key,
            expected_data_key_id=dk_id,
            expected_ciphertext_sha256=rec["ciphertext_sha256"],
            expected_plaintext_sha256=rec["plaintext_sha256"],
        )
        assert dec.plaintext_sha256 == rec["plaintext_sha256"]

    # Gate records carry both plaintext and ciphertext SHA-256 (O8 + S4).
    for gr in gate_ledger.records:
        assert gr.plaintext_sha256 is not None
        assert gr.ciphertext_sha256 is not None
        assert gr.plaintext_sha256 != gr.ciphertext_sha256

    # Expired grant refuses H5 upload.
    with h5py.File(sample_dir / "1-CG.h5", "w") as hf:
        hf.create_dataset("positions", data=[100, 200])
        hf.create_dataset("beta", data=[0.2, 0.8])
    expired_grant = ScopedStorageGrant(
        storage_endpoint_name="goliath-b2-new-data",
        provider="s3",
        bucket_or_container="goliath-omics",
        object_prefix="STU1/",
        allowed_object_keys=frozenset({"STU1/a1b2c3d4-e5f6-4a7b-8c9d-e0f1a2b3c4d5.h5"}),
        credentials={"access_key_id": "K", "secret_access_key": "S"},
        expires_at_utc=now_utc - timedelta(seconds=5),
        correlation_id="corr-exp",
    )
    with patch("methyl_worker.sample_archive.build_s3_client", return_value=mock_s3):
        with pytest.raises(StorageGrantExpiredError):
            upload_h5_files(
                sample_dir=sample_dir,
                h5_destination=dest,
                deid_mode=True,
                study_id=10,
                study_code="STU1",
                determination=det,
                grant=expired_grant,
                now=now_utc,
            )

    # Grant scoped to a different key refuses H5 upload.
    wrong_grant = ScopedStorageGrant(
        storage_endpoint_name="goliath-b2-new-data",
        provider="s3",
        bucket_or_container="goliath-omics",
        object_prefix="STU1/",
        allowed_object_keys=frozenset({"STU1/a1b2c3d4-e5f6-4a7b-8c9d-e0f1a2b3c4d5.h5"}),
        credentials={"access_key_id": "K", "secret_access_key": "S"},
        expires_at_utc=now_utc + timedelta(minutes=5),
        correlation_id="corr-wrong",
    )
    with patch("methyl_worker.sample_archive.build_s3_client", return_value=mock_s3):
        with pytest.raises(StorageGrantScopeError):
            upload_h5_files(
                sample_dir=sample_dir,
                h5_destination=dest,
                deid_mode=True,
                study_id=10,
                study_code="STU1",
                determination=det,
                grant=wrong_grant,
                now=now_utc,
            )
