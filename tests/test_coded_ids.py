"""Unit tests for HIPAA Phase B O5 (Coded IDs only) and O22 (Patient Code & ExternalID validation)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from methyl_domain.coded_ids import (
    CodedIdValidationError,
    IdentifierRejectionRule,
    check_identifier_code,
    generate_coded_id,
    is_valid_storage_object_key,
    validate_external_id,
    validate_patient_code,
    validate_sample_code,
    validate_storage_object_key,
)
from methyl_domain.fastq_storage import FileFastqStorageDefaults
from methyl_domain.sample_storage import S3SampleDestination
from methyl_utils.local_align import sample_scratch_name
from methyl_validation.sample_prep_planner import _merge_explicit_samples
from methyl_worker.client import WorkflowRestClient
from methyl_worker.giraffe_runner import _build_host_giraffe_command, PangenomeGraphBundle
from methyl_worker.parabricks_runner import ParabricksConfig, ParabricksPaths
from methyl_worker.sample_archive import _CloudClients, _target_from_model, _upload_one
from methyl_worker.task_models.nanopore_prep_models import DownloadNanoporeReadsTaskInput
from methyl_worker.task_models.proteomics_prep_models import DiannTaskInput
from methyl_worker.task_models.rna_prep_models import ParabricksRnaFq2bamTaskInput
from methyl_worker.task_models.sample_prep_models import (
    ArchiveSampleTaskInput,
    DownloadFastqTaskInput,
    ParabricksFq2bamTaskInput,
)
from pydantic import ValidationError


def test_generate_coded_id_produces_valid_random_base32_codes() -> None:
    codes = [generate_coded_id("PAT", length=8) for _ in range(256)]
    assert len(set(codes)) > 1
    for code in codes:
        assert code.startswith("PAT-")
        assert len(code) == len("PAT-") + 8
        assert validate_patient_code(code, pattern_kind="prefix_base32", strict=True) == code
        assert validate_sample_code(code) == code
    sample_codes = [generate_coded_id("SMP", length=8) for _ in range(256)]
    for code in sample_codes:
        assert validate_sample_code(code) == code


@pytest.mark.parametrize(
    ("planted_value", "expected_rule"),
    [
        ("", IdentifierRejectionRule.REJECT_EMPTY),
        ("   ", IdentifierRejectionRule.REJECT_EMPTY),
        ("Jane Doe", IdentifierRejectionRule.REJECT_PERSONAL_NAME),
        ("Doe, Jane", IdentifierRejectionRule.REJECT_PERSONAL_NAME),
        ("Dr. Alice", IdentifierRejectionRule.REJECT_PERSONAL_NAME),
        ("123-45-6789", IdentifierRejectionRule.REJECT_SSN),
        ("123456789", IdentifierRejectionRule.REJECT_SSN),
        ("555-867-5309", IdentifierRejectionRule.REJECT_PHONE),
        ("+15558675309", IdentifierRejectionRule.REJECT_PHONE),
        ("patient.test@example.org", IdentifierRejectionRule.REJECT_EMAIL),
        ("1985-04-12", IdentifierRejectionRule.REJECT_DATE),
        ("04/12/1985", IdentifierRejectionRule.REJECT_DATE),
        ("19850412", IdentifierRejectionRule.REJECT_DATE),
        ("Jan 12 1985", IdentifierRejectionRule.REJECT_DATE),
        ("MRN123456", IdentifierRejectionRule.REJECT_MRN_DIGIT_RUN),
        ("00123456", IdentifierRejectionRule.REJECT_MRN_DIGIT_RUN),
        ("SUBJ-1234567", IdentifierRejectionRule.REJECT_MRN_DIGIT_RUN),
        ("../escape", IdentifierRejectionRule.REJECT_INVALID_CHARS),
        ("bad/path", IdentifierRejectionRule.REJECT_INVALID_CHARS),
        ("TST-0001 ", IdentifierRejectionRule.REJECT_INVALID_CHARS),
    ],
)
def test_o22_rejects_identifier_like_values_without_echoing_raw_value(
    planted_value: str, expected_rule: IdentifierRejectionRule
) -> None:
    assert check_identifier_code(planted_value) == expected_rule
    with pytest.raises(CodedIdValidationError) as exc_info:
        validate_patient_code(planted_value, strict=False)
    assert exc_info.value.rule_hit == expected_rule.value
    # Rejection messages must NEVER echo the rejected raw value.
    if planted_value.strip():
        assert planted_value.strip() not in str(exc_info.value)


def test_o22_conforming_codes_and_institution_policies() -> None:
    assert validate_patient_code("TST-0000-0001", pattern_kind="prefix_base32", strict=True) == "TST-0000-0001"
    assert validate_patient_code("HG00621", pattern_kind="public_archive_accession", strict=False) == "HG00621"
    assert validate_external_id("HG00621", purpose="public_archive_accession") == "HG00621"
    assert validate_external_id(None, purpose="not_used") is None

    with pytest.raises(CodedIdValidationError) as exc_info:
        validate_external_id("HG00621", purpose="not_used")
    assert exc_info.value.rule_hit == IdentifierRejectionRule.REJECT_EXTERNAL_ID_NOT_USED.value

    with pytest.raises(CodedIdValidationError) as exc_info:
        validate_patient_code("S1", pattern_kind="prefix_base32", min_length=8, strict=False)
    assert exc_info.value.rule_hit == IdentifierRejectionRule.REJECT_PATTERN_MISMATCH.value


def test_o5_strict_mode_env_enforces_prefix_code_format(monkeypatch: pytest.MonkeyPatch) -> None:
    assert validate_sample_code("S1") == "S1"
    monkeypatch.setenv("GOLIATH_STRICT_CODED_IDS", "1")
    assert validate_sample_code("TST-0000-0001") == "TST-0000-0001"
    with pytest.raises(CodedIdValidationError) as exc_info:
        validate_sample_code("S1")
    assert exc_info.value.rule_hit == IdentifierRejectionRule.REJECT_PATTERN_MISMATCH.value


def test_o5_storage_object_key_validation() -> None:
    valid_key = "STD01/550e8400-e29b-41d4-a716-446655440000.fastq.gz"
    assert is_valid_storage_object_key(valid_key)
    assert validate_storage_object_key(valid_key) == valid_key

    for bad_key in (
        "STD01/Jane_Doe.fastq.gz",
        "STD01/TST-0000-0001.fastq.gz",
        "STD01/550e8400-e29b-11d4-a716-446655440000.fastq.gz",  # UUID v1, not v4
        "STD01/550e8400-e29b-41d4-0716-446655440000.fastq.gz",  # invalid variant nibble
        "550e8400-e29b-41d4-a716-446655440000.fastq.gz",  # missing study prefix
        "STD01/nested/550e8400-e29b-41d4-a716-446655440000.h5",  # extra path segment
    ):
        assert not is_valid_storage_object_key(bad_key)
        with pytest.raises(CodedIdValidationError) as exc_info:
            validate_storage_object_key(bad_key)
        assert exc_info.value.rule_hit == IdentifierRejectionRule.REJECT_INVALID_OBJECT_KEY.value


def test_o5_local_scratch_name_uses_validated_code_only(tmp_path: Path) -> None:
    name = sample_scratch_name("TST-0000-0001", tmp_path / "arm")
    assert name.startswith("TST-0000-0001-")
    with pytest.raises(CodedIdValidationError):
        sample_scratch_name("Jane Doe", tmp_path / "arm")


def test_o5_planner_refuses_non_conforming_sample_id(tmp_path: Path) -> None:
    storage = FileFastqStorageDefaults(type="file", basePath=str(tmp_path / "fastqs"))
    with pytest.raises(CodedIdValidationError):
        _merge_explicit_samples(
            [{"sampleId": "Jane Doe"}],
            str(tmp_path / "samples"),
            storage=storage,
        )


def test_o5_giraffe_command_uses_coded_rg_and_refuses_phi(tmp_path: Path) -> None:
    graph_dir = tmp_path / "graph"
    graph_dir.mkdir()
    gbz = graph_dir / "g.gbz"
    dist = graph_dir / "g.dist"
    min_f = graph_dir / "g.min"
    zip_f = graph_dir / "g.zipcodes"
    ref_p = graph_dir / "g.paths"
    for p in (gbz, dist, min_f, zip_f, ref_p):
        p.write_text("x", encoding="utf-8")
    fq1 = tmp_path / "r1.fq.gz"
    fq2 = tmp_path / "r2.fq.gz"
    fq1.write_text("x", encoding="utf-8")
    fq2.write_text("x", encoding="utf-8")
    ref_fa = tmp_path / "ref.fa"
    ref_fa.write_text(">chr1\nACGT\n", encoding="utf-8")
    bundle = PangenomeGraphBundle(
        gbz=gbz,
        dist=dist,
        minimizer=min_f,
        zipcodes=zip_f,
        ref_paths=ref_p,
        linear_ref_fasta=ref_fa,
    )
    cfg = ParabricksConfig(
        image="test",
        gpu_flags=(),
        bwa_threads=4,
        extra_docker_args=(),
        cleanup_tmp=True,
    )

    ok_paths = ParabricksPaths(
        sample_dir=tmp_path,
        sample_id="TST-0000-0001",
        reference_fasta=ref_fa,
        bam_path=tmp_path / "out.bam",
        qc_metrics_dir=tmp_path / "qc",
        qc_metrics_tar=tmp_path / "qc.tar",
        metrics_json=tmp_path / "metrics.json",
        dedup_metrics=tmp_path / "dedup.txt",
        log_path=tmp_path / "align.log",
        tmp_dir=tmp_path / "tmp",
    )
    cmd = _build_host_giraffe_command(cfg, ok_paths, bundle, [fq1, fq2])
    assert "--read-group=TST-0000-0001_rg" in cmd
    assert "--sample=TST-0000-0001" in cmd
    assert "--read-group-pu=TST-0000-0001" in cmd

    bad_paths = ParabricksPaths(
        sample_dir=tmp_path,
        sample_id="Jane Doe",
        reference_fasta=ref_fa,
        bam_path=tmp_path / "out.bam",
        qc_metrics_dir=tmp_path / "qc",
        qc_metrics_tar=tmp_path / "qc.tar",
        metrics_json=tmp_path / "metrics.json",
        dedup_metrics=tmp_path / "dedup.txt",
        log_path=tmp_path / "align.log",
        tmp_dir=tmp_path / "tmp",
    )
    with pytest.raises(CodedIdValidationError):
        _build_host_giraffe_command(cfg, bad_paths, bundle, [fq1, fq2])


def test_o5_upload_and_storage_audit_refuse_planted_name_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOLIATH_REQUIRE_UUID_OBJECT_KEYS", "1")
    local_file = tmp_path / "qc.json"
    local_file.write_text("{}", encoding="utf-8")
    dest = S3SampleDestination(
        type="s3",
        bucket="test-bucket",
        prefix="STD01",
        credentials={"authMode": "instance_profile"},
    )
    target = _target_from_model(dest)
    clients = _CloudClients()
    with pytest.raises(CodedIdValidationError) as exc_info:
        _upload_one(local_file, "Jane_Doe/qc.json", target, clients)
    assert exc_info.value.rule_hit == IdentifierRejectionRule.REJECT_INVALID_OBJECT_KEY.value

    client = WorkflowRestClient(base_url="https://localhost:8080/v1")
    client._post_json = MagicMock(return_value={"audit_id": 1})
    client._ensure_worker_session = MagicMock()

    with pytest.raises(CodedIdValidationError) as exc_info:
        client.report_storage_access_audit(
            worker_id=1,
            identity_token="tok",
            bucket_or_container="test-bucket",
            object_key="STD01/Jane_Doe.fastq.gz",
            operation="upload",
            provider="s3",
        )
    assert exc_info.value.rule_hit == IdentifierRejectionRule.REJECT_INVALID_OBJECT_KEY.value
    client._post_json.assert_not_called()

    valid_key = "STD01/550e8400-e29b-41d4-a716-446655440000.fastq.gz"
    res = client.report_storage_access_audit(
        worker_id=1,
        identity_token="tok",
        bucket_or_container="test-bucket",
        object_key=valid_key,
        operation="upload",
        provider="s3",
    )
    assert res == {"audit_id": 1}
    client._post_json.assert_called_once()


def test_o5_task_models_reject_non_conforming_sample_ids() -> None:
    with pytest.raises(ValidationError):
        DownloadFastqTaskInput(
            sampleId="Jane Doe",
            sampleDir="/work/samples/bad",
            fastqSource={"type": "file", "basePath": "/data"},
        )
    with pytest.raises(ValidationError):
        ParabricksFq2bamTaskInput(sampleId="123-45-6789", sampleDir="/work/samples/bad")
    with pytest.raises(ValidationError):
        ArchiveSampleTaskInput(
            sampleId="1985-04-12",
            sampleDir="/work/samples/bad",
            sampleDestination={"type": "file", "basePath": "/archive"},
        )
    with pytest.raises(ValidationError):
        ParabricksRnaFq2bamTaskInput(sampleId="MRN123456", sampleDir="/work/samples/bad")
    with pytest.raises(ValidationError):
        DiannTaskInput(sampleId="patient@example.com", sampleDir="/work/samples/bad")
    with pytest.raises(ValidationError):
        DownloadNanoporeReadsTaskInput(sampleId="555-867-5309", sampleDir="/work/samples/bad")
