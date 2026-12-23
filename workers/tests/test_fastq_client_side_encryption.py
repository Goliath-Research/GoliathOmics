"""Tests for PR-D: client-side envelope encryption of raw read files (FASTQ/FASTQ.gz/BAM/CRAM).

Uses synthetic FASTQ data only. Covers:
- Round-trip streaming AES-256-GCM encrypt/upload/download/decrypt for FASTQ & FASTQ.gz
- Tamper detection (byte flip, truncation, trailing bytes, header/key mismatch, wrong DEK)
- Multi-chunk large-file streaming
- Fail-closed behavior in production mode (GOLIATH_ENV=production / GOLIATH_REAL_DATA_TARGET=1)
- Non-production LocalDevStorageKeySession isolation & refusal in production
- Backward-compatible reads of legacy plaintext FASTQ objects (flagged as legacy)
- Temp-directory decryption with guaranteed cleanup on normal exit and exception (never /work)
- Zero key material or FASTQ plaintext leakage in logs
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import logging
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from methyl_domain.coded_ids import generate_coded_id
from methyl_domain.deid_export import DeidentificationDetermination
from methyl_domain.fastq_storage import FileFastqSource
from methyl_domain.sample_storage import FileSampleDestination
from methyl_domain.storage_encryption import (
    FORMAT_VERSION,
    MAGIC,
    LocalDevStorageKeySession,
    PlaintextWorkMountError,
    StorageEncryptionTamperError,
    StorageKeyProviderRequiredError,
    decrypt_file_streaming,
    encrypt_file_streaming,
    is_encrypted_storage_object,
    is_production_storage_mode,
    is_raw_read_file,
    read_encrypted_header,
    resolve_storage_key_session,
)
from methyl_worker.fastq_source import (
    decrypted_fastq_workspace,
    download_from_source,
    download_from_source_with_provenance,
)
from methyl_worker.sample_archive import archive_sample

SYNTHETIC_READ_SEQ = "ACGTACGTACGTACGTACGTACGTACGTACGT"
SYNTHETIC_READ_QUAL = "IIIIIIIIIIIIIIIIIIIIIIIIIIIIIIII"


def _make_synthetic_fastq(n_reads: int = 4, *, marker: str = "SYNTH") -> bytes:
    lines: list[str] = []
    for idx in range(1, n_reads + 1):
        lines.append(f"@{marker}_{idx} synthetic_header_{idx}/1")
        lines.append(SYNTHETIC_READ_SEQ)
        lines.append("+")
        lines.append(SYNTHETIC_READ_QUAL)
    return ("\n".join(lines) + "\n").encode("utf-8")


def _active_determination() -> DeidentificationDetermination:
    now_utc = datetime.now(timezone.utc)
    return DeidentificationDetermination(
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


def test_is_raw_read_file_covers_fastq_bam_cram() -> None:
    for name in (
        "S1_R1.fastq",
        "S1_R1.fq",
        "S1_R1.fastq.gz",
        "S1_R2.FQ.GZ",
        "S1.bam",
        "S1.cram",
    ):
        assert is_raw_read_file(name), name
    for name in ("qc.json", "manifest.json", "matrix.h5", "notes.txt"):
        assert not is_raw_read_file(name), name


def test_round_trip_archive_upload_and_temp_decrypt_with_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.delenv("GOLIATH_ENV", raising=False)
    monkeypatch.delenv("GOLIATH_REAL_DATA_TARGET", raising=False)
    work_dir = tmp_path / "shared_work"
    work_dir.mkdir()
    local_scratch = tmp_path / "local_scratch"
    local_scratch.mkdir()

    sample_dir = tmp_path / "sample_in"
    sample_dir.mkdir()
    sample_code = generate_coded_id("SMP")
    subject_code = generate_coded_id("PAT")
    fq_plain = _make_synthetic_fastq(8, marker="ROUNDTRIP")
    fq_gz_path = sample_dir / f"{sample_code}_R1.fastq.gz"
    with gzip.open(fq_gz_path, "wb") as gz:
        gz.write(fq_plain)

    storage_root = tmp_path / "object_store"
    storage_root.mkdir()
    kek = os.urandom(32)
    kek_b64 = base64.b64encode(kek).decode("ascii")
    kek_hex = kek.hex()

    recorded_meta: list[dict[str, Any]] = []
    with caplog.at_level(logging.DEBUG):
        with LocalDevStorageKeySession(kek=kek, work_root=work_dir) as dev_keys:
            res = archive_sample(
                sample_dir=sample_dir,
                sample_id=sample_code,
                sample_destination=FileSampleDestination(basePath=str(storage_root)),
                deid_mode=True,
                study_id=101,
                study_code="STDY01",
                subject_code=subject_code,
                determination=_active_determination(),
                key_session=dev_keys,
                storage_endpoint_name="local-test-store",
                stored_object_registrar=recorded_meta.append,
            )

            assert res["sampleArchived"] is True
            assert len(res["storedObjects"]) == 1
            meta_rec = recorded_meta[0]
            assert meta_rec["file_kind"] == "fastq"
            assert meta_rec["data_key_id"]
            assert meta_rec["format_version"] == FORMAT_VERSION
            assert meta_rec["ciphertext_sha256"] != meta_rec["plaintext_sha256"]
            assert meta_rec["encryption_manifest"]["data_key_id"] == meta_rec["data_key_id"]
            assert meta_rec["encryption_manifest"]["plaintext_sha256"] == meta_rec["plaintext_sha256"]
            assert meta_rec["encryption_manifest"]["ciphertext_sha256"] == meta_rec["ciphertext_sha256"]

            # Stored bytes on object storage must be GLTHENC1 ciphertext, never plaintext.
            stored_obj_path = storage_root / meta_rec["object_key"]
            assert stored_obj_path.is_file()
            assert is_encrypted_storage_object(stored_obj_path)
            raw_stored = stored_obj_path.read_bytes()
            assert raw_stored.startswith(MAGIC)
            assert SYNTHETIC_READ_SEQ.encode("ascii") not in raw_stored
            assert b"ROUNDTRIP" not in raw_stored

            # Decrypt into an isolated 0700 temp workspace (off /work), verify exact bytes,
            # and verify temp workspace is deleted on context exit.
            src = FileFastqSource(basePath=str(storage_root), prefix="STDY01")
            with decrypted_fastq_workspace(
                src,
                key_session=dev_keys,
                storage_endpoint_name="local-test-store",
                base_dir=local_scratch,
                work_root=work_dir,
            ) as ws:
                temp_dir = ws.temp_dir
                assert temp_dir.is_dir()
                assert stat.S_IMODE(temp_dir.stat().st_mode) == 0o700
                assert ws.legacy_plaintext_keys == []
                assert len(ws.files) == 1
                assert len(ws.provenance) == 1
                prov = ws.provenance[0]
                assert prov.is_legacy_plaintext is False
                assert prov.data_key_id == meta_rec["data_key_id"]
                assert prov.plaintext_sha256 == meta_rec["plaintext_sha256"]
                decrypted_bytes = Path(ws.files[0]).read_bytes()
                assert hashlib.sha256(decrypted_bytes).hexdigest() == meta_rec["plaintext_sha256"]
                with gzip.open(ws.files[0], "rb") as gz_in:
                    text = gz_in.read().decode("utf-8")
                assert SYNTHETIC_READ_SEQ in text

            assert not temp_dir.exists()

    # Verify zero key material or read sequences ever appeared in logs.
    log_text = caplog.text
    assert kek_b64 not in log_text
    assert kek_hex not in log_text
    assert SYNTHETIC_READ_SEQ not in log_text
    assert "ROUNDTRIP" not in log_text


def test_temp_decrypt_workspace_cleans_up_on_exception_and_refuses_work_mount(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GOLIATH_ENV", raising=False)
    monkeypatch.delenv("GOLIATH_REAL_DATA_TARGET", raising=False)
    work_dir = tmp_path / "shared_work"
    work_dir.mkdir()
    local_scratch = tmp_path / "local_scratch"
    local_scratch.mkdir()

    storage_root = tmp_path / "store"
    (storage_root / "STDY01").mkdir(parents=True)
    legacy_fq = storage_root / "STDY01" / "legacy_R1.fastq"
    legacy_fq.write_bytes(_make_synthetic_fastq(2, marker="EXC"))
    src = FileFastqSource(basePath=str(storage_root), prefix="STDY01")

    # Refuses decrypting onto shared /work.
    with pytest.raises(PlaintextWorkMountError):
        with decrypted_fastq_workspace(src, base_dir=work_dir, work_root=work_dir):
            pass

    # Cleans up temp directory even when caller raises inside the context.
    captured_dir: Path | None = None
    with pytest.raises(RuntimeError, match="aligner_boom"):
        with decrypted_fastq_workspace(src, base_dir=local_scratch, work_root=work_dir) as ws:
            captured_dir = ws.temp_dir
            assert captured_dir.is_dir()
            raise RuntimeError("aligner_boom")
    assert captured_dir is not None and not captured_dir.exists()


def test_tamper_detection_and_large_multichunk_streaming(tmp_path: Path) -> None:
    work_dir = tmp_path / "shared_work"
    work_dir.mkdir()
    local_dir = tmp_path / "local"
    local_dir.mkdir()

    # ~8 MiB synthetic FASTQ streamed in 256 KiB chunks (32+ chunks).
    unit = _make_synthetic_fastq(64, marker="BIGSTREAM")
    repeats = (8 * 1024 * 1024) // len(unit) + 1
    src_fq = local_dir / "large_synth.fastq"
    with src_fq.open("wb") as fh:
        for _ in range(repeats):
            fh.write(unit)

    obj_key = "STDY01/11111111-2222-4333-8444-555555555555.fastq"
    subject_code = generate_coded_id("PAT")
    dek = os.urandom(32)
    dk_id = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    ct_path = local_dir / "large_synth.fastq.enc"

    enc = encrypt_file_streaming(
        src_fq,
        ct_path,
        data_key=dek,
        data_key_id=dk_id,
        storage_endpoint_name="ep-stream",
        object_key=obj_key,
        subject_code=subject_code,
        chunk_size=256 * 1024,
    )
    assert enc.chunk_count >= 32
    assert enc.plaintext_size == src_fq.stat().st_size
    assert read_encrypted_header(ct_path).chunk_size == 256 * 1024

    # Clean decrypt matches byte-for-byte.
    out_fq = local_dir / "large_synth.dec.fastq"
    dec = decrypt_file_streaming(
        ct_path,
        out_fq,
        data_key=dek,
        expected_storage_endpoint_name="ep-stream",
        expected_object_key=obj_key,
        expected_data_key_id=dk_id,
        expected_plaintext_sha256=enc.plaintext_sha256,
        expected_ciphertext_sha256=enc.ciphertext_sha256,
        work_root=work_dir,
    )
    assert dec.plaintext_sha256 == enc.plaintext_sha256
    assert dec.chunk_count == enc.chunk_count
    assert hashlib.sha256(out_fq.read_bytes()).hexdigest() == enc.plaintext_sha256

    # 1. Flipped byte in ciphertext payload -> StorageEncryptionTamperError.
    tampered_flip = local_dir / "tampered_flip.enc"
    raw = bytearray(ct_path.read_bytes())
    raw[-20] ^= 0x01
    tampered_flip.write_bytes(raw)
    with pytest.raises(StorageEncryptionTamperError):
        decrypt_file_streaming(
            tampered_flip,
            local_dir / "out1.fq",
            data_key=dek,
            expected_storage_endpoint_name="ep-stream",
            expected_object_key=obj_key,
            work_root=work_dir,
        )

    # 2. Truncated stream -> StorageEncryptionTamperError.
    tampered_trunc = local_dir / "tampered_trunc.enc"
    tampered_trunc.write_bytes(ct_path.read_bytes()[:-32])
    with pytest.raises(StorageEncryptionTamperError):
        decrypt_file_streaming(
            tampered_trunc,
            local_dir / "out2.fq",
            data_key=dek,
            expected_storage_endpoint_name="ep-stream",
            expected_object_key=obj_key,
            work_root=work_dir,
        )

    # 3. Trailing bytes after final chunk -> StorageEncryptionTamperError.
    tampered_trail = local_dir / "tampered_trail.enc"
    tampered_trail.write_bytes(ct_path.read_bytes() + b"\x00")
    with pytest.raises(StorageEncryptionTamperError):
        decrypt_file_streaming(
            tampered_trail,
            local_dir / "out3.fq",
            data_key=dek,
            expected_storage_endpoint_name="ep-stream",
            expected_object_key=obj_key,
            work_root=work_dir,
        )

    # 4. Object-key / endpoint mismatch -> StorageEncryptionTamperError.
    with pytest.raises(StorageEncryptionTamperError):
        decrypt_file_streaming(
            ct_path,
            local_dir / "out4.fq",
            data_key=dek,
            expected_storage_endpoint_name="wrong-endpoint",
            expected_object_key=obj_key,
            work_root=work_dir,
        )

    # 5. Wrong DEK -> StorageEncryptionTamperError.
    with pytest.raises(StorageEncryptionTamperError):
        decrypt_file_streaming(
            ct_path,
            local_dir / "out5.fq",
            data_key=os.urandom(32),
            expected_storage_endpoint_name="ep-stream",
            expected_object_key=obj_key,
            work_root=work_dir,
        )


@pytest.mark.parametrize(
    ("env_key", "env_val"),
    [("GOLIATH_ENV", "production"), ("GOLIATH_REAL_DATA_TARGET", "1")],
)
def test_fail_closed_in_production_without_key_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env_key: str,
    env_val: str,
) -> None:
    monkeypatch.delenv("GOLIATH_ENV", raising=False)
    monkeypatch.delenv("GOLIATH_REAL_DATA_TARGET", raising=False)
    monkeypatch.setenv(env_key, env_val)

    # LocalDevStorageKeySession must fail closed in production.
    with pytest.raises(StorageKeyProviderRequiredError):
        LocalDevStorageKeySession()

    # resolve_storage_key_session must fail closed even with allow_local_dev=True.
    with pytest.raises(StorageKeyProviderRequiredError):
        resolve_storage_key_session(allow_local_dev=True)

    # archive_sample with a FASTQ must fail closed when no key provider is configured.
    sample_dir = tmp_path / "sample_in"
    sample_dir.mkdir()
    sample_code = generate_coded_id("SMP")
    (sample_dir / f"{sample_code}_R1.fastq").write_bytes(_make_synthetic_fastq(2))
    dest_root = tmp_path / "dest"
    dest_root.mkdir()

    with pytest.raises(StorageKeyProviderRequiredError):
        archive_sample(
            sample_dir=sample_dir,
            sample_id=sample_code,
            sample_destination=FileSampleDestination(basePath=str(dest_root)),
            deid_mode=True,
            study_id=101,
            study_code="STDY01",
            determination=_active_determination(),
            allow_local_dev_keys=True,
        )


def test_backward_compatible_legacy_plaintext_read_is_flagged_and_encrypted_without_key_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.delenv("GOLIATH_ENV", raising=False)
    monkeypatch.delenv("GOLIATH_REAL_DATA_TARGET", raising=False)
    work_dir = tmp_path / "shared_work"
    work_dir.mkdir()
    local_dir = tmp_path / "local"
    local_dir.mkdir()

    store = tmp_path / "legacy_store"
    (store / "STDY01").mkdir(parents=True)
    legacy_bytes = _make_synthetic_fastq(3, marker="LEGACYPLAIN")
    (store / "STDY01" / "old_sample_R1.fastq").write_bytes(legacy_bytes)

    src = FileFastqSource(basePath=str(store), prefix="STDY01")
    with caplog.at_level(logging.WARNING):
        with LocalDevStorageKeySession(work_root=work_dir) as dev_keys:
            prov = download_from_source_with_provenance(
                src,
                local_dir / "out_legacy",
                key_session=dev_keys,
                work_root=work_dir,
            )
    assert len(prov) == 1
    assert prov[0].is_legacy_plaintext is True
    assert prov[0].data_key_id is None
    assert Path(prov[0].local_path).read_bytes() == legacy_bytes
    assert "flagged as legacy" in caplog.text
    assert SYNTHETIC_READ_SEQ not in caplog.text

    # Downloading an encrypted GLTHENC1 object without a key session must fail closed
    # and never leave ciphertext bytes at the target path.
    enc_store = tmp_path / "enc_store"
    (enc_store / "STDY01").mkdir(parents=True)
    obj_key = "STDY01/99999999-8888-4777-8666-555555555555.fastq"
    src_plain = local_dir / "plain.fastq"
    src_plain.write_bytes(legacy_bytes)
    encrypt_file_streaming(
        src_plain,
        enc_store / obj_key,
        data_key=os.urandom(32),
        data_key_id="12345678-1234-4123-8123-123456789abc",
        storage_endpoint_name="ep-enc",
        object_key=obj_key,
        subject_code=generate_coded_id("PAT"),
    )
    enc_src = FileFastqSource(basePath=str(enc_store), prefix="STDY01")
    out_dir = local_dir / "out_no_key"
    with pytest.raises(StorageKeyProviderRequiredError):
        download_from_source(enc_src, out_dir, work_root=work_dir)
    assert not list(out_dir.glob("*.fastq"))


def test_is_production_storage_mode_matches_goliath_prod() -> None:
    assert is_production_storage_mode({}) is False
    assert is_production_storage_mode({"GOLIATH_ENV": "development"}) is False
    assert is_production_storage_mode({"GOLIATH_ENV": "production"}) is True
    assert is_production_storage_mode({"GOLIATH_ENV": "goliath-prod"}) is True
    assert is_production_storage_mode({"GOLIATH_ENV": "omics_production"}) is True
    assert is_production_storage_mode({"GOLIATH_REAL_DATA_TARGET": "1"}) is True
