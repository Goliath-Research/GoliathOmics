"""Unit tests for O14 (FileKind / Determination), O8 (de-identification export), and O15 (SNP CpG policy)."""

from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import h5py
import numpy as np
import pytest
from pydantic import TypeAdapter

from methyl_domain.coded_ids import is_valid_storage_object_key
from methyl_domain.cpg_matrix_policy import (
    CpgMatrixPolicy,
    CpgMatrixPolicyError,
    load_common_variant_reference,
)
from methyl_domain.deid_export import (
    ALLOWED_H5_ATTRS,
    FILE_KIND_CATALOG,
    DeidentificationDetermination,
    DeidExportError,
    ExportedArtifact,
    GateLedger,
    admit_intake_batch,
    assert_file_kind_exportable,
    assert_object_admitted,
    build_provider_object_metadata,
    main as deid_cli_main,
    prepare_export_batch,
    rewrite_fastq_file,
    rewrite_fastq_pair,
    sanitize_h5_file,
    sanitize_qc_json_file,
)
from methyl_domain.sample_storage import SampleDestinationLocation
from methyl_worker.h5_upload import upload_h5_files
from methyl_worker.sample_archive import archive_sample

_GOLDEN_DIR = Path(__file__).resolve().parent / "golden" / "deid"
_DEST_ADAPTER = TypeAdapter(SampleDestinationLocation)
_DOC_SHA = "a" * 64


def _active_determination(
    *,
    covered: tuple[str, ...] = ("fastq", "h5", "matrix", "qc_json"),
    status: str = "active",
    days_remaining: int = 180,
) -> DeidentificationDetermination:
    now = datetime.now(timezone.utc)
    return DeidentificationDetermination(
        determination_id=101,
        study_id=7,
        basis="expert_determination",
        covered_file_kinds=covered,
        conditions="Synthetic expert determination conditions for test study.",
        determined_at_utc=now - timedelta(days=10),
        review_due_at_utc=now + timedelta(days=days_remaining),
        document_sha256=_DOC_SHA,
        status=status,  # type: ignore[arg-type]
    )


def _write_synthetic_h5(path: Path, *, chrom: str = "chr1") -> None:
    """Create a synthetic H5 containing planted attributes and GRCh38 SNP-overlapping CpGs."""
    with h5py.File(path, "w") as fh:
        fh.attrs["format_version"] = "1.0"
        fh.attrs["genome_build"] = "GRCh38"
        fh.attrs["context"] = "CG"
        fh.attrs["chrom"] = chrom
        # Planted identifying attributes that O8 must strip
        fh.attrs["patient_name"] = "Doe, Jane"
        fh.attrs["source_path"] = "/mnt/clinic/raw/sample_alpha.bam"
        fh.attrs["original_filename"] = "Doe_Jane_chr1.h5"

        g = fh.create_group("methylation_data")
        # Positions 10497 and 10525 overlap synthetic GRCh38 common SNPs; 10500 and 10600 do not.
        g.create_dataset("pos", data=np.array([10497, 10500, 10525, 10600], dtype=np.uint32))
        g.create_dataset("mC", data=np.array([15, 20, 12, 30], dtype=np.uint32))
        g.create_dataset("uC", data=np.array([5, 10, 8, 10], dtype=np.uint32))
        g.create_dataset("tnc", data=np.array([1, 1, 1, 1], dtype=np.uint8))
        g.create_dataset("beta", data=np.array([0.75, 0.666, 0.6, 0.75], dtype=np.float64))


# ---------------------------------------------------------------------------
# O14: FileKind catalog and DeidentificationDetermination checks
# ---------------------------------------------------------------------------
def test_file_kind_catalog_refuses_bam_and_unknown_kinds() -> None:
    assert FILE_KIND_CATALOG["bam"].exportable is False
    assert FILE_KIND_CATALOG["fastq"].determination_required is True
    assert FILE_KIND_CATALOG["h5"].determination_required is True
    assert FILE_KIND_CATALOG["qc_json"].determination_required is False

    det = _active_determination()
    with pytest.raises(DeidExportError, match="file_kind_not_exportable"):
        assert_file_kind_exportable("bam", determination=det)

    with pytest.raises(DeidExportError, match="file_kind_unknown"):
        assert_file_kind_exportable("vcf", determination=det)

    with pytest.raises(DeidExportError, match="determination_missing_or_expired"):
        assert_file_kind_exportable("fastq", determination=None)

    revoked = _active_determination(status="revoked")
    with pytest.raises(DeidExportError, match="determination_missing_or_expired"):
        assert_file_kind_exportable("fastq", determination=revoked)

    expired = DeidentificationDetermination(
        determination_id=102,
        study_id=7,
        basis="expert_determination",
        covered_file_kinds=("fastq",),
        conditions="Expired determination",
        determined_at_utc=datetime.now(timezone.utc) - timedelta(days=400),
        review_due_at_utc=datetime.now(timezone.utc) - timedelta(days=5),
        document_sha256=_DOC_SHA,
        status="active",
    )
    with pytest.raises(DeidExportError, match="determination_missing_or_expired"):
        assert_file_kind_exportable("fastq", determination=expired)


def test_determination_rejects_bam_in_covered_kinds() -> None:
    with pytest.raises(DeidExportError, match="file_kind_not_exportable"):
        _active_determination(covered=("fastq", "bam"))


# ---------------------------------------------------------------------------
# O8: Golden fixture tests for FASTQ, QC JSON, H5, UUID keys, and GateRecord
# ---------------------------------------------------------------------------
def test_fastq_pair_header_rewrite_matches_golden_fixtures(tmp_path: Path) -> None:
    r1_out = tmp_path / "out_R1.fastq"
    r2_out = tmp_path / "out_R2.fastq"
    pair_count, sha1, sha2 = rewrite_fastq_pair(
        _GOLDEN_DIR / "synthetic_R1.fastq",
        _GOLDEN_DIR / "synthetic_R2.fastq",
        r1_out,
        r2_out,
    )
    assert pair_count == 3
    assert len(sha1) == 64
    assert len(sha2) == 64
    assert r1_out.read_text(encoding="utf-8") == (_GOLDEN_DIR / "expected_R1.fastq").read_text(encoding="utf-8")
    assert r2_out.read_text(encoding="utf-8") == (_GOLDEN_DIR / "expected_R2.fastq").read_text(encoding="utf-8")

    # Also verify gzipped FASTQ works and strips all planted strings
    gz_in = tmp_path / "in.fastq.gz"
    gz_in.write_bytes(gzip.compress((_GOLDEN_DIR / "synthetic_R1.fastq").read_bytes()))
    gz_out = tmp_path / "out.fastq.gz"
    n, _ = rewrite_fastq_file(gz_in, gz_out)
    assert n == 3
    out_text = gzip.decompress(gz_out.read_bytes()).decode("ascii")
    assert out_text == (_GOLDEN_DIR / "expected_R1.fastq").read_text(encoding="utf-8")
    for leaked in ("INST01", "FLOWCELLA", "SYNTH_PATIENT", "Doe", "/home/clinic", "repeat_header"):
        assert leaked not in out_text


def test_fastq_unparseable_and_mate_mismatch_refused(tmp_path: Path) -> None:
    bad = tmp_path / "corrupt.fastq"
    bad.write_text("NOT_A_FASTQ_HEADER\nACGT\n+\nIIII\n", encoding="utf-8")
    with pytest.raises(DeidExportError, match="fastq_unparseable"):
        rewrite_fastq_file(bad, tmp_path / "out.fastq")

    short_r2 = tmp_path / "short_R2.fastq"
    short_r2.write_text("@hdr\nACGT\n+\nIIII\n", encoding="utf-8")
    with pytest.raises(DeidExportError, match="fastq_mate_count_mismatch"):
        rewrite_fastq_pair(
            _GOLDEN_DIR / "synthetic_R1.fastq",
            short_r2,
            tmp_path / "m1.fastq",
            tmp_path / "m2.fastq",
        )


def test_qc_json_allow_list_matches_golden_fixture(tmp_path: Path) -> None:
    out_qc = tmp_path / "clean.qc.json"
    cleaned, sha = sanitize_qc_json_file(_GOLDEN_DIR / "synthetic_qc_dirty.json", out_qc)
    expected = json.loads((_GOLDEN_DIR / "expected_qc_clean.json").read_text(encoding="utf-8"))
    assert cleaned == expected
    assert len(sha) == 64
    text = out_qc.read_text(encoding="utf-8")
    for planted in ("Doe", "Springfield", "original_filename", "patient_name", "/mnt/clinic", "1234567"):
        assert planted not in text

    # Strict mode refuses planted unknown keys and disallowed nested strings
    with pytest.raises(DeidExportError, match="qc_json_disallowed_(?:key|content)"):
        sanitize_qc_json_file(
            _GOLDEN_DIR / "synthetic_qc_dirty.json",
            tmp_path / "strict.json",
            reject_unknown_keys=True,
        )
    unknown_only = tmp_path / "unknown_key.json"
    unknown_only.write_text('{"status": "passed", "patient_name": "ALPHA"}', encoding="utf-8")
    with pytest.raises(DeidExportError, match="qc_json_disallowed_key"):
        sanitize_qc_json_file(unknown_only, tmp_path / "strict2.json", reject_unknown_keys=True)


def test_h5_sanitization_strips_planted_attributes_and_refuses_corrupt(tmp_path: Path) -> None:
    dirty_h5 = tmp_path / "1-CG.h5"
    _write_synthetic_h5(dirty_h5)
    clean_h5 = tmp_path / "clean.h5"
    sha, pol_res = sanitize_h5_file(dirty_h5, clean_h5)
    assert len(sha) == 64
    assert pol_res is None

    with h5py.File(clean_h5, "r") as fh:
        assert set(fh.attrs.keys()).issubset(ALLOWED_H5_ATTRS)
        assert "patient_name" not in fh.attrs
        assert "source_path" not in fh.attrs
        assert "original_filename" not in fh.attrs

    bad_h5 = tmp_path / "bad.h5"
    bad_h5.write_bytes(b"not-an-hdf5-file")
    with pytest.raises(DeidExportError, match="h5_unparseable"):
        sanitize_h5_file(bad_h5, tmp_path / "bad_out.h5")


def test_prepare_export_and_intake_admit_rules(tmp_path: Path) -> None:
    det = _active_determination()
    dirty_h5 = tmp_path / "input" / "1-CG.h5"
    dirty_h5.parent.mkdir()
    _write_synthetic_h5(dirty_h5)

    out_dir = tmp_path / "export"
    batch, tier1_map = prepare_export_batch(
        study_id=7,
        study_code="STUDY_DEMO",
        output_dir=out_dir,
        determination=det,
        fastq_pairs=[(_GOLDEN_DIR / "synthetic_R1.fastq", _GOLDEN_DIR / "synthetic_R2.fastq")],
        qc_json_files=[_GOLDEN_DIR / "synthetic_qc_dirty.json"],
        h5_files=[dirty_h5],
    )
    assert len(batch.artifacts) == 4
    assert len(tier1_map) == 4
    for art in batch.artifacts:
        assert is_valid_storage_object_key(art.object_key)
        assert art.object_key.startswith("STUDY_DEMO/")
        assert set(art.provider_metadata.keys()) == {"content-sha256", "format-version"}
        # Original filenames must never appear in ExportBatch
        assert "synthetic_R1" not in art.object_key
        assert "1-CG" not in art.object_key

    ledger = GateLedger()
    # Refused without active DUA (O12)
    refused_dua = admit_intake_batch(
        study_id=7,
        study_code="STUDY_DEMO",
        artifacts=batch.artifacts,
        active_dua=False,
        determination=det,
        ledger=ledger,
    )
    assert refused_dua.admitted is False
    assert refused_dua.reason_code == "dua_missing_or_inactive"

    # Refused without active determination (O14)
    refused_det = admit_intake_batch(
        study_id=7,
        study_code="STUDY_DEMO",
        artifacts=batch.artifacts,
        active_dua=True,
        determination=None,
        ledger=ledger,
    )
    assert refused_det.admitted is False
    assert refused_det.reason_code == "determination_missing_or_expired"

    # Refused when a file is unparseable
    bad_art = ExportedArtifact(
        object_key=batch.artifacts[0].object_key,
        file_kind="fastq",
        plaintext_sha256=batch.artifacts[0].plaintext_sha256,
        provider_metadata=batch.artifacts[0].provider_metadata,
        output_path=batch.artifacts[0].output_path,
        parse_ok=False,
    )
    refused_parse = admit_intake_batch(
        study_id=7,
        study_code="STUDY_DEMO",
        artifacts=[bad_art],
        active_dua=True,
        determination=det,
        ledger=ledger,
    )
    assert refused_parse.admitted is False
    assert refused_parse.reason_code == "file_unparseable"

    # Task claim refuses before admission
    with pytest.raises(DeidExportError, match="gate_record_missing"):
        assert_object_admitted(batch.artifacts[0].object_key, ledger)

    # Admitted when active DUA + active determination + parseable files
    admitted = admit_intake_batch(
        study_id=7,
        study_code="STUDY_DEMO",
        artifacts=batch.artifacts,
        active_dua=True,
        determination=det,
        ledger=ledger,
    )
    assert admitted.admitted is True
    assert len(admitted.gate_records) == 4
    for rec in admitted.gate_records:
        assert rec.plaintext_sha256 is not None and len(rec.plaintext_sha256) == 64
        assert rec.object_key is not None
        assert_object_admitted(rec.object_key, ledger)


def test_partner_cli_isolates_tier1_map_outside_export_dir(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    det = _active_determination()
    det_path = tmp_path / "det.json"
    det_path.write_text(
        json.dumps(
            {
                "determination_id": det.determination_id,
                "study_id": det.study_id,
                "basis": det.basis,
                "covered_file_kinds": list(det.covered_file_kinds),
                "conditions": det.conditions,
                "determined_at_utc": det.determined_at_utc.isoformat().replace("+00:00", "Z"),
                "review_due_at_utc": det.review_due_at_utc.isoformat().replace("+00:00", "Z"),
                "document_sha256": det.document_sha256,
                "status": "active",
            }
        ),
        encoding="utf-8",
    )
    export_dir = tmp_path / "export"

    # Refuses placing tier1 map inside export_dir
    rc_bad = deid_cli_main(
        [
            "--study-id", "7",
            "--study-code", "STUDY_CLI",
            "--output-dir", str(export_dir),
            "--tier1-map-out", str(export_dir / "leak_map.json"),
            "--determination-json", str(det_path),
            "--qc-json", str(_GOLDEN_DIR / "synthetic_qc_dirty.json"),
            "--active-dua",
        ]
    )
    assert rc_bad == 2

    tier1_map_path = tmp_path / "tier1_only" / "map.json"
    rc_ok = deid_cli_main(
        [
            "--study-id", "7",
            "--study-code", "STUDY_CLI",
            "--output-dir", str(export_dir),
            "--tier1-map-out", str(tier1_map_path),
            "--determination-json", str(det_path),
            "--fastq-pair", str(_GOLDEN_DIR / "synthetic_R1.fastq"), str(_GOLDEN_DIR / "synthetic_R2.fastq"),
            "--qc-json", str(_GOLDEN_DIR / "synthetic_qc_dirty.json"),
            "--active-dua",
        ]
    )
    assert rc_ok == 0
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["admitted"] is True
    assert len(out_json["gate_records"]) == 3
    assert tier1_map_path.is_file()
    assert len(json.loads(tier1_map_path.read_text(encoding="utf-8"))) == 3


# ---------------------------------------------------------------------------
# O15: SNP-overlapping CpGs in per-CpG results + H5 upload wiring
# ---------------------------------------------------------------------------
def test_cpg_matrix_policy_mask_flag_and_refuse(tmp_path: Path) -> None:
    ref = load_common_variant_reference("GRCh38")
    assert ref.synthetic is True
    assert ref.contains("chr1", 10497)
    assert ref.contains("1", 10525)
    assert not ref.contains("chr1", 10500)

    src_h5 = tmp_path / "1-CG.h5"
    _write_synthetic_h5(src_h5)

    # Study not needing per-CpG values -> refused
    refuse_policy = CpgMatrixPolicy(study_id=7, genome_build="GRCh38", allow_per_cpg_matrix=False, snp_action="mask")
    with pytest.raises(CpgMatrixPolicyError, match="per_cpg_matrix_not_allowed_for_study"):
        refuse_policy.apply_to_h5_file(src_h5, tmp_path / "never.h5")

    # Mask mode zeroes counts and sets beta=NaN at overlapping CpGs (10497, 10525)
    mask_policy = CpgMatrixPolicy(
        study_id=7,
        genome_build="GRCh38",
        allow_per_cpg_matrix=True,
        snp_action="mask",
        policy_version="cpg-mask-v2",
    )
    masked_path = tmp_path / "masked.h5"
    mask_res = mask_policy.apply_to_h5_file(src_h5, masked_path)
    assert mask_res.snp_overlapping_cpgs == 2
    assert mask_res.masked_cpgs == 2
    assert mask_res.flagged_cpgs == 0
    with h5py.File(masked_path, "r") as fh:
        assert fh.attrs["cpg_policy_version"] == "cpg-mask-v2"
        assert fh.attrs["snp_reference_version"] == ref.reference_version
        assert fh.attrs["snp_action"] == "mask"
        mc = fh["methylation_data/mC"][...]
        uc = fh["methylation_data/uC"][...]
        beta = fh["methylation_data/beta"][...]
        snp_flag = fh["methylation_data/snp_flag"][...]
        assert list(mc) == [0, 20, 0, 30]
        assert list(uc) == [0, 10, 0, 10]
        assert list(snp_flag) == [1, 0, 1, 0]
        assert np.isnan(beta[0]) and np.isnan(beta[2])
        assert not np.isnan(beta[1]) and not np.isnan(beta[3])

    # Flag mode preserves counts and marks snp_flag=1 at overlapping CpGs
    flag_policy = CpgMatrixPolicy(
        study_id=7,
        genome_build="GRCh38",
        allow_per_cpg_matrix=True,
        snp_action="flag",
        policy_version="cpg-flag-v1",
    )
    flagged_path = tmp_path / "flagged.h5"
    flag_res = flag_policy.apply_to_h5_file(src_h5, flagged_path)
    assert flag_res.snp_overlapping_cpgs == 2
    assert flag_res.masked_cpgs == 0
    assert flag_res.flagged_cpgs == 2
    with h5py.File(flagged_path, "r") as fh:
        assert list(fh["methylation_data/mC"][...]) == [15, 20, 12, 30]
        assert list(fh["methylation_data/snp_flag"][...]) == [1, 0, 1, 0]


def test_h5_upload_and_sample_archive_wire_deid_cpg_policy_and_uuid_audit(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S_ALPHA"
    sample_dir.mkdir()
    _write_synthetic_h5(sample_dir / "1-CG.h5")
    (sample_dir / "S_ALPHA_1.fastq").write_text(
        (_GOLDEN_DIR / "synthetic_R1.fastq").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (sample_dir / "S_ALPHA.json").write_text(
        (_GOLDEN_DIR / "synthetic_qc_dirty.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    det = _active_determination()
    cpg_pol = CpgMatrixPolicy(
        study_id=7,
        genome_build="GRCh38",
        allow_per_cpg_matrix=True,
        snp_action="mask",
        policy_version="cpg-prod-v1",
    )
    ledger = GateLedger()
    audit_client = MagicMock()
    mock_s3 = MagicMock()
    mock_s3.head_object.side_effect = Exception("not found")

    dest = _DEST_ADAPTER.validate_python(
        {
            "type": "s3",
            "bucket": "omics-results-tier",
            "prefix": "STUDY_DEMO/",
            "region": "us-east-1",
            "credentials": {"authMode": "instance_profile"},
        }
    )

    with patch("methyl_worker.sample_archive.build_s3_client", return_value=mock_s3):
        h5_out = upload_h5_files(
            sample_dir=sample_dir,
            h5_destination=dest,
            deid_mode=True,
            study_id=7,
            study_code="STUDY_DEMO",
            determination=det,
            cpg_policy=cpg_pol,
            gate_ledger=ledger,
            audit_client=audit_client,
            worker_id=11,
            identity_token="tok",
        )
    assert h5_out["uploadedCount"] == 1
    assert h5_out["cpgPolicyVersions"] == ["cpg-prod-v1"]
    uploaded_key = h5_out["uploadedFiles"][0]
    assert is_valid_storage_object_key(uploaded_key)
    assert ledger.has_admitted_record(uploaded_key)

    # Provider metadata passed to S3 must be strictly content-sha256 + format-version
    s3_call = mock_s3.upload_file.call_args
    extra_args = s3_call.kwargs.get("ExtraArgs") or {}
    assert set(extra_args["Metadata"].keys()) == {"content-sha256", "format-version"}

    # Storage audit received UUID object key only
    audit_client.report_storage_access_audit.assert_called_once()
    assert audit_client.report_storage_access_audit.call_args.kwargs["object_key"] == uploaded_key

    # Full archive_sample in deid_mode writes UUID-keyed cleaned FASTQ + QC + H5
    archive_root = tmp_path / "archive_file"
    file_dest = _DEST_ADAPTER.validate_python(
        {"type": "file", "basePath": str(archive_root), "prefix": "STUDY_DEMO/"}
    )
    arch_ledger = GateLedger()
    arch_out = archive_sample(
        sample_dir=sample_dir,
        sample_id="S_ALPHA",
        sample_destination=file_dest,
        mode="full",
        deid_mode=True,
        study_id=7,
        study_code="STUDY_DEMO",
        determination=det,
        cpg_policy=cpg_pol,
        gate_ledger=arch_ledger,
    )
    assert arch_out["uploadedCount"] == 3
    for key in arch_out["uploadedFiles"]:
        assert is_valid_storage_object_key(key)
        assert arch_ledger.has_admitted_record(key)
        assert (archive_root / key).is_file()
