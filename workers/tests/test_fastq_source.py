"""Tests for cloud and local FASTQ ingest."""

from __future__ import annotations

import base64
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from methyl_domain.fastq_storage import (
    AzureFastqSource,
    CredentialRefCredentials,
    FileFastqSource,
    S3ExplicitKeysCredentials,
    S3FastqSource,
)
from methyl_domain.storage_encryption import (
    LeaseBoundStorageKeySession,
    PlaintextWorkMountError,
    encrypt_file_streaming,
)
from methyl_domain.storage_secrets import (
    ScopedStorageGrant,
    StorageGrantExpiredError,
    StorageGrantScopeError,
)
from methyl_worker.fastq_source import download_from_source


def _write_fastq(path: Path, content: bytes = b"ACGT") -> None:
    path.write_bytes(content)
    os.utime(path, (1_700_000_000.0, 1_700_000_000.0))


def _file_source(base_path: Path, prefix: str = "") -> FileFastqSource:
    return FileFastqSource(basePath=str(base_path), prefix=prefix)


def _s3_source(prefix: str) -> S3FastqSource:
    return S3FastqSource(
        bucket="methyl-cohort",
        prefix=prefix,
        credentials=S3ExplicitKeysCredentials(
            accessKeyId="AKIA",
            secretAccessKey="secret",
        ),
    )


def _azure_source(prefix: str) -> AzureFastqSource:
    return AzureFastqSource(
        account="methylstore",
        container="plasma",
        prefix=prefix,
        credentials={"authMode": "default_credential"},
    )


def test_local_fetch_succeeds_when_utime_and_copystat_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """geesefs returns EPERM from os.utime and shutil.copystat; fetch must finish.

    ``OSError(EPERM)`` is a ``PermissionError``. ``_touch_mtime`` must tolerate
    that ``OSError`` or the download fails after the bytes are copied.
    """
    src = tmp_path / "source"
    src.mkdir()
    (src / "S1_1.fastq.gz").write_bytes(b"read1")
    (src / "S1_2.fastq.gz").write_bytes(b"read2")

    def _deny(*_args: object, **_kwargs: object) -> None:
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr(os, "utime", _deny)
    monkeypatch.setattr(shutil, "copystat", _deny)

    dest = tmp_path / "dest"
    files = download_from_source(_file_source(src), dest)

    assert sorted(Path(p).name for p in files) == ["S1_1.fastq.gz", "S1_2.fastq.gz"]
    assert (dest / "S1_1.fastq.gz").read_bytes() == b"read1"
    assert (dest / "S1_2.fastq.gz").read_bytes() == b"read2"


def test_local_folder_downloads_all_fastq_gz(tmp_path: Path) -> None:
    src = tmp_path / "source"
    src.mkdir()
    _write_fastq(src / "S1_1.fastq.gz", b"read1")
    _write_fastq(src / "S1_2.fastq.gz", b"read2")
    (src / "notes.txt").write_text("ignore")

    dest = tmp_path / "dest"
    files = download_from_source(_file_source(src), dest)

    assert sorted(Path(p).name for p in files) == ["S1_1.fastq.gz", "S1_2.fastq.gz"]
    assert (dest / "S1_1.fastq.gz").read_bytes() == b"read1"
    assert (dest / "S1_2.fastq.gz").read_bytes() == b"read2"


def test_local_download_skips_unchanged_size_and_mtime(tmp_path: Path) -> None:
    src = tmp_path / "source"
    src.mkdir()
    fastq = src / "S1_1.fastq.gz"
    _write_fastq(fastq, b"same")

    dest = tmp_path / "dest"
    download_from_source(_file_source(src), dest)
    target = dest / "S1_1.fastq.gz"
    first_mtime = target.stat().st_mtime

    import time

    time.sleep(0.01)
    _write_fastq(fastq, b"same")
    download_from_source(_file_source(src), dest)

    assert target.read_bytes() == b"same"
    assert target.stat().st_mtime == first_mtime


def test_local_download_refreshes_when_size_changes(tmp_path: Path) -> None:
    src = tmp_path / "source"
    src.mkdir()
    fastq = src / "S1_1.fastq.gz"
    _write_fastq(fastq, b"old")

    dest = tmp_path / "dest"
    download_from_source(_file_source(src), dest)

    _write_fastq(fastq, b"new-content")
    download_from_source(_file_source(src), dest)
    assert (dest / "S1_1.fastq.gz").read_bytes() == b"new-content"


@patch("methyl_worker.fastq_source.build_s3_client")
def test_s3_folder_download(mock_s3_client: MagicMock, tmp_path: Path) -> None:
    client = MagicMock()
    mock_s3_client.return_value = client
    client.get_paginator.return_value.paginate.return_value = [
        {
            "Contents": [
                {
                    "Key": "plasma/S1/S1_1.fastq.gz",
                    "Size": 4,
                    "LastModified": datetime(2024, 6, 1, tzinfo=timezone.utc),
                },
                {
                    "Key": "plasma/S1/S1_2.fastq.gz",
                    "Size": 4,
                    "LastModified": datetime(2024, 6, 1, tzinfo=timezone.utc),
                },
            ]
        }
    ]

    def fake_download(bucket: str, key: str, target: str, **kwargs) -> None:
        Path(target).write_bytes(key.encode())

    client.download_file.side_effect = fake_download

    dest = tmp_path / "sample"
    files = download_from_source(_s3_source("plasma/S1/"), dest)

    assert sorted(Path(p).name for p in files) == ["S1_1.fastq.gz", "S1_2.fastq.gz"]
    assert client.download_file.call_count == 2
    assert mock_s3_client.call_count == 1
    assert "Config" in client.download_file.call_args.kwargs


@patch("methyl_worker.fastq_source.build_s3_client")
def test_s3_preserves_subprefix_paths_when_basenames_collide(
    mock_s3_client: MagicMock, tmp_path: Path
) -> None:
    client = MagicMock()
    mock_s3_client.return_value = client
    client.get_paginator.return_value.paginate.return_value = [
        {
            "Contents": [
                {
                    "Key": "plasma/S1/lane1/S1_1.fastq.gz",
                    "Size": 5,
                    "LastModified": datetime(2024, 6, 1, tzinfo=timezone.utc),
                },
                {
                    "Key": "plasma/S1/lane2/S1_1.fastq.gz",
                    "Size": 6,
                    "LastModified": datetime(2024, 6, 1, tzinfo=timezone.utc),
                },
            ]
        }
    ]

    def fake_download(bucket: str, key: str, target: str, **kwargs) -> None:
        Path(target).write_bytes(key.encode())

    client.download_file.side_effect = fake_download

    dest = tmp_path / "sample"
    files = download_from_source(_s3_source("plasma/S1/"), dest)

    assert sorted(files) == sorted(
        [
            str(dest / "lane1" / "S1_1.fastq.gz"),
            str(dest / "lane2" / "S1_1.fastq.gz"),
        ]
    )
    assert (dest / "lane1" / "S1_1.fastq.gz").read_bytes() == b"plasma/S1/lane1/S1_1.fastq.gz"
    assert (dest / "lane2" / "S1_1.fastq.gz").read_bytes() == b"plasma/S1/lane2/S1_1.fastq.gz"


@patch("methyl_worker.fastq_source.build_s3_client")
def test_s3_skips_download_when_size_and_mtime_match(mock_s3_client: MagicMock, tmp_path: Path) -> None:
    client = MagicMock()
    mock_s3_client.return_value = client
    last_modified = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
    client.get_paginator.return_value.paginate.return_value = [
        {
            "Contents": [
                {
                    "Key": "plasma/S1/S1_1.fastq.gz",
                    "Size": 5,
                    "LastModified": last_modified,
                }
            ]
        }
    ]

    dest = tmp_path / "sample"
    dest.mkdir()
    target = dest / "S1_1.fastq.gz"
    target.write_bytes(b"reads")
    os.utime(target, (last_modified.timestamp(), last_modified.timestamp()))

    files = download_from_source(_s3_source("plasma/S1/"), dest)

    assert files == [str(target)]
    client.download_file.assert_not_called()
    assert mock_s3_client.call_count == 1


@patch("methyl_worker.fastq_source.build_azure_blob_service")
def test_azure_folder_download(mock_azure_service: MagicMock, tmp_path: Path) -> None:
    service = MagicMock()
    mock_azure_service.return_value = service
    container = MagicMock()
    service.get_container_client.return_value = container

    blob1 = MagicMock()
    blob1.name = "plasma/S1/S1_1.fastq.gz"
    blob1.size = 6
    blob1.last_modified = datetime(2024, 6, 2, tzinfo=timezone.utc)
    blob2 = MagicMock()
    blob2.name = "plasma/S1/S1_2.fastq.gz"
    blob2.size = 6
    blob2.last_modified = datetime(2024, 6, 2, tzinfo=timezone.utc)
    container.list_blobs.return_value = [blob1, blob2]

    blob_client = MagicMock()

    def download_blob():
        payload = MagicMock()

        def readinto(handle):
            handle.write(b"ACGTAC")

        payload.readinto = readinto
        return payload

    blob_client.download_blob.side_effect = download_blob
    service.get_blob_client.return_value = blob_client

    dest = tmp_path / "sample"
    files = download_from_source(_azure_source("S1/"), dest)

    assert sorted(Path(p).name for p in files) == ["S1_1.fastq.gz", "S1_2.fastq.gz"]
    assert service.get_blob_client.call_count == 2
    mock_azure_service.assert_called_once()


@patch("methyl_worker.fastq_source.build_azure_blob_service")
def test_azure_preserves_subprefix_paths_when_basenames_collide(
    mock_azure_service: MagicMock, tmp_path: Path
) -> None:
    service = MagicMock()
    mock_azure_service.return_value = service
    container = MagicMock()
    service.get_container_client.return_value = container

    blob1 = MagicMock()
    blob1.name = "S1/lane1/S1_1.fastq.gz"
    blob1.size = 5
    blob1.last_modified = datetime(2024, 6, 2, tzinfo=timezone.utc)
    blob2 = MagicMock()
    blob2.name = "S1/lane2/S1_1.fastq.gz"
    blob2.size = 6
    blob2.last_modified = datetime(2024, 6, 2, tzinfo=timezone.utc)
    container.list_blobs.return_value = [blob1, blob2]

    def make_blob_client(container: str, blob: str) -> MagicMock:
        blob_client = MagicMock()

        def download_blob():
            payload = MagicMock()

            def readinto(handle):
                handle.write(blob.encode())

            payload.readinto = readinto
            return payload

        blob_client.download_blob.side_effect = download_blob
        return blob_client

    service.get_blob_client.side_effect = make_blob_client

    dest = tmp_path / "sample"
    files = download_from_source(_azure_source("S1/"), dest)

    assert sorted(files) == sorted(
        [
            str(dest / "lane1" / "S1_1.fastq.gz"),
            str(dest / "lane2" / "S1_1.fastq.gz"),
        ]
    )
    assert (dest / "lane1" / "S1_1.fastq.gz").read_bytes() == b"S1/lane1/S1_1.fastq.gz"
    assert (dest / "lane2" / "S1_1.fastq.gz").read_bytes() == b"S1/lane2/S1_1.fastq.gz"
    mock_azure_service.assert_called_once()


@patch("methyl_worker.fastq_source.build_azure_blob_service")
def test_azure_empty_prefix_lists_container(mock_azure_service: MagicMock, tmp_path: Path) -> None:
    service = MagicMock()
    mock_azure_service.return_value = service
    container = MagicMock()
    service.get_container_client.return_value = container
    container.list_blobs.return_value = []

    dest = tmp_path / "sample"
    with pytest.raises(RuntimeError, match="No FASTQ files found"):
        download_from_source(_azure_source("S1/"), dest)

    mock_azure_service.assert_called_once()


def test_s3_credential_ref_fastq_download_grant_expiry_scope_and_audit(tmp_path: Path) -> None:
    """HIPAA S3: credential_ref downloads use scoped grants, fail closed on expiry/wrong key, and audit."""
    uuid_key = "STU1/a1b2c3d4-e5f6-4a7b-8c9d-e0f1a2b3c4d5.fastq.gz"
    other_key = "STU1/b2c3d4e5-f6a7-4b8c-9d0e-f1a2b3c4d5e6.fastq.gz"
    base_time = datetime(2026, 12, 12, 18, 0, 0, tzinfo=timezone.utc)

    source = S3FastqSource(
        bucket="goliath-omics",
        prefix="STU1/",
        credentials=CredentialRefCredentials(
            storageEndpointName="goliath-b2-new-data",
            allowedObjectKeys=[uuid_key],
        ),
    )

    s3_client = MagicMock()
    paginator = MagicMock()
    paginator.paginate.return_value = [
        {"Contents": [{"Key": uuid_key, "Size": 16, "LastModified": base_time}]}
    ]
    s3_client.get_paginator.return_value = paginator
    s3_client.download_file.side_effect = lambda _b, _k, p, Config=None: Path(p).write_bytes(
        b"@r1\nACGT\n+\nIIII\n"
    )

    audit_client = MagicMock()
    audit_client.request_storage_credentials.return_value = {
        "storage_endpoint_name": "goliath-b2-new-data",
        "provider": "s3",
        "bucket_or_container": "goliath-omics",
        "object_prefix": "STU1/",
        "credentials": {
            "access_key_id": "TEMP_KEY",
            "secret_access_key": "TEMP_SEC",
            "session_token": "TEMP_TOK",
        },
        "lease_duration_seconds": 60,
        "correlation_id": "corr-fq-ab1c",
        "audit_id": 55,
    }

    with patch("methyl_worker.fastq_source.build_s3_client", return_value=s3_client):
        files = download_from_source(
            source,
            tmp_path / "out",
            audit_client=audit_client,
            worker_id=12,
            identity_token="tok-ab1c",
            node_execution_id=99,
            now=base_time,
        )

    assert len(files) == 1
    audit_client.request_storage_credentials.assert_called_once()
    audit_client.report_storage_access_audit.assert_called_once()
    audit_kwargs = audit_client.report_storage_access_audit.call_args.kwargs
    assert audit_kwargs["object_key"] == uuid_key
    assert audit_kwargs["operation"] == "read"
    assert audit_kwargs["correlation_id"] == "corr-fq-ab1c"

    # Expired grant fails closed.
    expired_grant = ScopedStorageGrant(
        storage_endpoint_name="goliath-b2-new-data",
        provider="s3",
        bucket_or_container="goliath-omics",
        object_prefix="STU1/",
        allowed_object_keys=frozenset({uuid_key}),
        credentials={"access_key_id": "K", "secret_access_key": "S"},
        expires_at_utc=base_time - timedelta(seconds=1),
        correlation_id="corr-expired",
    )
    with patch("methyl_worker.fastq_source.build_s3_client", return_value=s3_client):
        with pytest.raises(StorageGrantExpiredError):
            download_from_source(
                source,
                tmp_path / "out_expired",
                grant=expired_grant,
                now=base_time,
            )

    # Grant scoped to a different UUID key fails closed.
    wrong_key_grant = ScopedStorageGrant(
        storage_endpoint_name="goliath-b2-new-data",
        provider="s3",
        bucket_or_container="goliath-omics",
        object_prefix="STU1/",
        allowed_object_keys=frozenset({other_key}),
        credentials={"access_key_id": "K", "secret_access_key": "S"},
        expires_at_utc=base_time + timedelta(minutes=5),
        correlation_id="corr-wrong-key",
    )
    with patch("methyl_worker.fastq_source.build_s3_client", return_value=s3_client):
        with pytest.raises(StorageGrantScopeError):
            download_from_source(
                source,
                tmp_path / "out_wrong_key",
                grant=wrong_key_grant,
                now=base_time,
            )


def test_partner_storage_fastq_download_reports_audit_and_s4_decrypt(tmp_path: Path) -> None:
    """Option 1 partner storage still audits; S4 encrypted FASTQs decrypt to local scratch only."""
    uuid_key = "STU1/c3d4e5f6-a7b8-4c9d-8e0f-a1b2c3d4e5f6.fastq"
    plain_src = tmp_path / "orig.fastq"
    plain_bytes = b"@r1\nACGTACGT\n+\nIIIIIIII\n" * 60
    plain_src.write_bytes(plain_bytes)
    ct_blob = tmp_path / "remote.enc"
    dek = b"\x22" * 32
    dk_id = "33333333-4444-4555-8666-777777777777"
    encrypt_file_streaming(
        plain_src,
        ct_blob,
        data_key=dek,
        data_key_id=dk_id,
        storage_endpoint_name="goliath-b2-new-data",
        object_key=uuid_key,
        subject_code="SUBJ-AB1C",
        chunk_size=1024,
    )

    now_utc = datetime.now(timezone.utc)
    s3_client = MagicMock()
    paginator = MagicMock()
    paginator.paginate.return_value = [
        {"Contents": [{"Key": uuid_key, "Size": ct_blob.stat().st_size, "LastModified": now_utc}]}
    ]
    s3_client.get_paginator.return_value = paginator
    s3_client.download_file.side_effect = lambda _b, _k, p, Config=None: shutil.copyfile(
        ct_blob, Path(p)
    )

    g3_client = MagicMock()
    g3_client.release_storage_data_key.return_value = {
        "data_key_id": dk_id,
        "data_key_b64": base64.b64encode(dek).decode("ascii"),
        "lease_expires_at_utc": (now_utc + timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
        "subject_ref": "SUBJ-AB1C",
    }

    fake_work = tmp_path / "work"
    fake_work.mkdir()

    with LeaseBoundStorageKeySession(
        client=g3_client,
        worker_id=3,
        identity_token="tok-ab1c",
        node_execution_id=88,
        work_root=fake_work,
    ) as ks:
        with patch("methyl_worker.fastq_source.build_s3_client", return_value=s3_client):
            # Plaintext destination under /work is refused.
            with pytest.raises(PlaintextWorkMountError):
                download_from_source(
                    _s3_source("STU1/"),
                    fake_work / "samples",
                    audit_client=g3_client,
                    worker_id=3,
                    identity_token="tok-ab1c",
                    node_execution_id=88,
                    storage_endpoint_name="goliath-b2-new-data",
                    key_session=ks,
                    work_root=fake_work,
                )

            # Local scratch destination succeeds, decrypts cleanly, and audits.
            out_dir = tmp_path / "local_scratch"
            files = download_from_source(
                _s3_source("STU1/"),
                out_dir,
                audit_client=g3_client,
                worker_id=3,
                identity_token="tok-ab1c",
                node_execution_id=88,
                storage_endpoint_name="goliath-b2-new-data",
                key_session=ks,
                work_root=fake_work,
            )

    assert len(files) == 1
    assert Path(files[0]).read_bytes() == plain_bytes
    g3_client.release_storage_data_key.assert_called_once()
    g3_client.report_storage_access_audit.assert_called_once()
    assert g3_client.report_storage_access_audit.call_args.kwargs["object_key"] == uuid_key
