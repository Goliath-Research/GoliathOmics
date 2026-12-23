"""Phase 4 unit and integration tests for Nanopore bacterial methylome support.

Uses synthetic contig names (TST_BACT_CHR1, TST_BACT_PLAS1) and synthetic sample
IDs (TST-0000-0001..TST-0000-0008) only.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List, Optional

import h5py
import numpy as np
import pytest

from methyl_alignment_qc.core.metrics_family import (
    MetricsFamily,
    detect_metrics_family,
)
from methyl_centroid.config import MethylCentroidConfig
from methyl_centroid.methyl_centroid import MethylCentroid
from methyl_domain.fastq_storage import AzureFastqSource, FileFastqSource, S3FastqSource
from methyl_enricher.preset_registry import get_library_presets
from methyl_extraction_qc.guardrails import evaluate_guardrails
from methyl_extraction_qc.models.config import ExtractionQCGuardrailConfig
from methyl_mapper.gtf_regions import build_gene_bodies_bed, build_sp_regions_bed
from methyl_utils import CONTEXT_SHIFT, CONTEXT_UNKNOWN, METHYL_SAMPLE_DTYPE, STRAND_SHIFT
from methyl_utils.methyl_centroid_pair import MethylCentroidPair
from methyl_utils.pipeline_config import GroupConfig, ProjectConfig
from methyl_worker.action_runtime import find_catalog_entry, validate_catalog_linkage
from methyl_worker.capabilities import resolve_worker_capabilities
from methyl_worker.handlers import execute_task
from methyl_worker.nanopore_basecall_runner import run_nanopore_basecall
from methyl_worker.nanopore_qc_runner import run_nanopore_align_qc, run_validate_mod_bam
from methyl_worker.nanopore_source import (
    detect_nanopore_input_kind,
    download_nanopore_from_source,
)
from methyl_worker.task_schema_export import check_task_schema_drift
from omics_features.bacterial_motif import run_bacterial_motif_compare
from omics_features.feature_store import write_sample_features

REPO_ROOT = Path(__file__).resolve().parents[2]


def _write_synthetic_ref(path: Path) -> Path:
    seq_chr1 = ("ACGATCGATCCCAGGAACGTACGATCGATC" * 80)[:2000]
    seq_plas1 = ("GGATCCCCAGGCCTGGATCGATCG" * 30)[:600]
    path.write_text(f">TST_BACT_CHR1\n{seq_chr1}\n>TST_BACT_PLAS1\n{seq_plas1}\n", encoding="utf-8")
    return path


def _write_synthetic_bam(
    bam_path: Path,
    *,
    coordinate_sorted: bool = True,
    with_mm: bool = True,
    mapped: bool = True,
    read_len: int = 800,
    n_reads: int = 40,
    qscore: int = 20,
    create_bai: bool = True,
) -> Optional[Path]:
    try:
        import pysam  # type: ignore
    except ImportError:
        return None

    header = {
        "HD": {"VN": "1.6", "SO": "coordinate" if coordinate_sorted else "unsorted"},
        "SQ": [
            {"SN": "TST_BACT_CHR1", "LN": 2000},
            {"SN": "TST_BACT_PLAS1", "LN": 600},
        ],
    }
    raw_path = bam_path if not coordinate_sorted else bam_path.with_suffix(".unsorted.bam")
    seq = ("ACGATCGATCCCAGGT" * ((read_len // 16) + 1))[:read_len]
    with pysam.AlignmentFile(str(raw_path), "wb", header=header) as out:
        for idx in range(n_reads):
            a = pysam.AlignedSegment()
            a.query_name = f"read_{idx:03d}"
            a.query_sequence = seq
            a.flag = 0 if mapped else 4
            if mapped:
                a.reference_id = 0 if idx % 4 != 3 else 1
                a.reference_start = (idx * 25) % 400
                a.mapping_quality = 60
                a.cigarstring = f"{read_len}M"
            else:
                a.reference_id = -1
                a.reference_start = -1
                a.mapping_quality = 0
            a.query_qualities = pysam.qualitystring_to_array(chr(qscore + 33) * read_len)
            if with_mm:
                a.set_tag("MM", "A+a?,0;C+m?,0;")
                a.set_tag("ML", [240, 230])
            out.write(a)
    if coordinate_sorted:
        pysam.sort("-o", str(bam_path), str(raw_path))
        raw_path.unlink(missing_ok=True)
    if create_bai and coordinate_sorted:
        pysam.index(str(bam_path))
    return bam_path


def _write_sample_methyl_h5(
    h5_path: Path, *, chrom: str, context: str, rows_data: List[tuple[int, int, int, int]]
) -> Path:
    arr = np.zeros(len(rows_data), dtype=METHYL_SAMPLE_DTYPE)
    for i, (pos, mc, uc, strand) in enumerate(rows_data):
        arr[i]["pos"] = pos
        arr[i]["mC"] = mc
        arr[i]["uC"] = uc
        arr[i]["tnc"] = (strand << STRAND_SHIFT) | (CONTEXT_UNKNOWN << CONTEXT_SHIFT) | 1
    with h5py.File(h5_path, "w") as h5:
        h5.create_dataset("methylation_data", data=arr)
        h5.attrs["chrom"] = chrom
        h5.attrs["context"] = context
        h5.attrs["strand_specific"] = True
        h5.attrs["coord_base"] = 1
    return h5_path


def test_phase4_catalog_linkage_schemas_and_w17_policy() -> None:
    policy_mod = pytest.importorskip("goliath_app.actions.output_schema_policy")
    validate_output_schema_policy = policy_mod.validate_output_schema_policy
    assert validate_catalog_linkage() == []
    new_actions = [
        "sample.download_nanopore_reads",
        "sample.nanopore_basecall",
        "sample.goliath_longread_align",
        "sample.validate_mod_bam",
        "sample.nanopore_align_qc",
        "sample.goliath_mod_extract",
        "sample.goliath_motif_profile",
        "sample.delete_nanopore_reads",
        "pipeline.bacterial_motif_compare",
        "pipeline.bacterial_natural_envelope",
    ]
    for action_name in new_actions:
        entry = find_catalog_entry(action_name)
        assert entry is not None, f"missing action in catalog: {action_name}"

    assert check_task_schema_drift() == []

    catalog_doc = json.loads((REPO_ROOT / "schemas/actions/catalog.json").read_text(encoding="utf-8"))
    sub_doc = {"actions": {k: catalog_doc["actions"][k] for k in new_actions}}
    assert validate_output_schema_policy(sub_doc) == []


def test_nanopore_capabilities_detection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_align = tmp_path / "methylGrapher"
    fake_align.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    fake_ext = tmp_path / "goliath-extractor"
    fake_ext.write_text("#!/bin/sh\necho --mod-bam\n", encoding="utf-8")
    os.chmod(fake_align, 0o755)
    os.chmod(fake_ext, 0o755)

    monkeypatch.setenv("GOLIATH_ALIGN_BIN", str(fake_align))
    monkeypatch.setenv("GOLIATH_EXTRACTOR_BIN", str(fake_ext))
    monkeypatch.setenv("GOLIATH_EXTRACTOR_MODBAM_ENABLED", "1")
    monkeypatch.delenv("METHYL_NANOPORE_BASECALL_IMAGE", raising=False)
    monkeypatch.delenv("METHYL_NANOPORE_BASECALL_BIN", raising=False)
    monkeypatch.setattr("methyl_worker.capabilities._gpu_available", lambda: False)
    monkeypatch.setattr(
        "methyl_worker.capabilities._cli_on_path",
        lambda name: True if name in {"samtools", str(fake_align)} else shutil.which(name) is not None,
    )

    caps = resolve_worker_capabilities()
    assert "nanopore-download" in caps
    assert "nanopore-cleanup" in caps
    assert "bacterial-motif-compare" in caps
    assert "nanopore-qc" in caps
    assert "nanopore.validate_mod_bam" in caps
    assert "goliath_align.longread" in caps
    assert "goliath_align.motif_profile" in caps
    assert "goliath_extractor.modbam" in caps
    assert "nanopore.basecall_plugin" not in caps

    fake_bc = tmp_path / "custom-basecaller"
    fake_bc.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    os.chmod(fake_bc, 0o755)
    monkeypatch.setenv("METHYL_NANOPORE_BASECALL_BIN", str(fake_bc))
    monkeypatch.setattr("methyl_worker.capabilities.shutil.which", lambda x: str(x) if Path(str(x)).is_file() else "/usr/bin/" + str(x))
    caps_with_bc = resolve_worker_capabilities()
    assert "nanopore.basecall_plugin" in caps_with_bc


def test_nanopore_source_and_credential_ref_fail_closed(tmp_path: Path) -> None:
    src_dir = tmp_path / "source_pod5"
    src_dir.mkdir()
    (src_dir / "reads_0001.pod5").write_bytes(b"POD5SIM")
    dest_dir = tmp_path / "dest_pod5"
    files = download_nanopore_from_source(
        FileFastqSource(basePath=str(tmp_path), prefix="source_pod5"),
        dest_dir,
    )
    assert len(files) == 1
    assert detect_nanopore_input_kind(files) == "pod5"

    bam_src = tmp_path / "TST-0000-0001.modbam.bam"
    bam_written = _write_synthetic_bam(bam_src, coordinate_sorted=True, with_mm=True)
    if bam_written is not None:
        dest_bam = tmp_path / "dest_modbam"
        bam_files = download_nanopore_from_source(
            FileFastqSource(basePath=str(bam_src), prefix=""),
            dest_bam,
        )
        assert detect_nanopore_input_kind(bam_files) == "modbam"

    ubam_src = tmp_path / "TST-0000-0002.ubam.bam"
    ubam_written = _write_synthetic_bam(ubam_src, coordinate_sorted=False, with_mm=True, mapped=False)
    if ubam_written is not None:
        dest_ubam = tmp_path / "dest_ubam"
        ubam_files = download_nanopore_from_source(
            FileFastqSource(basePath=str(ubam_src), prefix=""),
            dest_ubam,
        )
        assert detect_nanopore_input_kind(ubam_files) == "ubam"

    az_missing_cred = AzureFastqSource(
        account="acct",
        container="cont",
        prefix="TST-0000-0001/",
        credentials={"authMode": "encrypted_file", "path": str(tmp_path / "missing.cred")},
    )
    with pytest.raises(Exception):
        download_nanopore_from_source(az_missing_cred, tmp_path / "fail_closed")


def test_nanopore_basecall_hook_fail_closed_and_mocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample_dir = tmp_path / "TST-0000-0003"
    sample_dir.mkdir(parents=True)
    (sample_dir / "batch0.pod5").write_bytes(b"POD5")
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(tmp_path / "local_tmp"))
    monkeypatch.delenv("METHYL_NANOPORE_BASECALL_IMAGE", raising=False)
    monkeypatch.delenv("METHYL_NANOPORE_BASECALL_BIN", raising=False)

    with pytest.raises(RuntimeError, match="basecaller plugin"):
        run_nanopore_basecall(
            sample_id="TST-0000-0003",
            sample_dir=sample_dir,
            input_json={"sampleId": "TST-0000-0003", "sampleDir": str(sample_dir)},
        )

    def _fake_subproc(cmd, capture_output=True, text=True, check=False):
        out_idx = cmd.index("--out-bam") + 1
        Path(cmd[out_idx]).write_bytes(b"UBAM_STUB")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setenv("METHYL_NANOPORE_BASECALL_BIN", "/bin/true")
    monkeypatch.setattr("methyl_worker.nanopore_basecall_runner.shutil.which", lambda p: p)
    monkeypatch.setattr("methyl_worker.nanopore_basecall_runner.subprocess.run", _fake_subproc)
    res = run_nanopore_basecall(
        sample_id="TST-0000-0003",
        sample_dir=sample_dir,
        input_json={"sampleId": "TST-0000-0003", "sampleDir": str(sample_dir)},
    )
    assert Path(res["ubamPath"]).is_file()


def test_nanopore_validate_and_align_qc_metrics_family(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("pysam")
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(tmp_path / "local_tmp"))
    sample_dir = tmp_path / "TST-0000-0004"
    sample_dir.mkdir()
    bam_path = sample_dir / "TST-0000-0004.bam"
    _write_synthetic_bam(bam_path, coordinate_sorted=True, with_mm=True, read_len=800, n_reads=40)

    val_res = run_validate_mod_bam(
        sample_id="TST-0000-0004",
        sample_dir=sample_dir,
        input_json={"sampleId": "TST-0000-0004", "sampleDir": str(sample_dir)},
    )
    assert val_res["coordinateSorted"] is True
    assert val_res["modTagsPresent"] is True
    assert set(val_res["modCodesFound"]) >= {"a", "m"}

    fam, prov_path, _prov = detect_metrics_family(sample_dir, "TST-0000-0004")
    assert fam == MetricsFamily.NANOPORE_LINEAR
    assert prov_path is not None

    qc_res = run_nanopore_align_qc(
        sample_id="TST-0000-0004",
        sample_dir=sample_dir,
        input_json={"sampleId": "TST-0000-0004", "sampleDir": str(sample_dir)},
    )
    assert qc_res["nanoporeQcPass"] is True
    assert qc_res["guardrails"]["metrics_family"] == "nanopore_linear"

    bad_dir = tmp_path / "TST-0000-0005"
    bad_dir.mkdir()
    _write_synthetic_bam(bad_dir / "TST-0000-0005.bam", coordinate_sorted=True, with_mm=False, read_len=150, n_reads=5)
    bad_qc = run_nanopore_align_qc(
        sample_id="TST-0000-0005",
        sample_dir=bad_dir,
        input_json={"sampleId": "TST-0000-0005", "sampleDir": str(bad_dir)},
    )
    assert bad_qc["nanoporeQcPass"] is False
    assert "mod_tags_present" in bad_qc["guardrails"]["failed_metrics"]
    assert "read_length_n50" in bad_qc["guardrails"]["failed_metrics"]


def test_runners_align_extract_motif_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(tmp_path / "local_tmp"))
    ref = _write_synthetic_ref(tmp_path / "ref.fa")
    sample_dir = tmp_path / "TST-0000-0006"
    sample_dir.mkdir()
    (sample_dir / "reads.bam").write_bytes(b"UBAM")

    fake_align = tmp_path / "methylGrapher"
    fake_align.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    os.chmod(fake_align, 0o755)
    monkeypatch.setenv("GOLIATH_ALIGN_BIN", str(fake_align))

    fake_ext = tmp_path / "goliath-extractor"
    fake_ext.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    os.chmod(fake_ext, 0o755)
    monkeypatch.setenv("GOLIATH_EXTRACTOR_BIN", str(fake_ext))

    def _fake_align_subproc(cmd, capture_output=True, text=True, check=False):
        out_bam = Path(cmd[cmd.index("-out_bam") + 1])
        out_bam.parent.mkdir(parents=True, exist_ok=True)
        out_bam.write_bytes(b"ALIGNED_BAM")
        Path(f"{out_bam}.bai").write_bytes(b"BAI")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("methyl_worker.goliath_longread_align_runner.subprocess.run", _fake_align_subproc)
    align_out = execute_task(
        "goliath_align.longread",
        "sample.goliath_longread_align",
        {
            "tool": "GoliathLongReadAlign",
            "sampleId": "TST-0000-0006",
            "sampleDir": str(sample_dir),
            "referenceFasta": str(ref),
            "resolvedConfig": {"device": "cpu", "mapper": "mojo"},
        },
    )
    assert align_out.output.status == "ok"
    assert align_out.output.modTagsPreserved is True

    def _fake_ext_subproc(cmd, capture_output=True, text=True, check=False):
        assert "--mod-bam" in cmd
        assert "--mod-contexts" in cmd
        assert "--chrom-mapping" in cmd
        assert "--bam" not in cmd
        assert "--reference" not in cmd
        assert "--sample-id" not in cmd
        out_dir = Path(cmd[cmd.index("--output-dir") + 1])
        assert out_dir.name == "TST-0000-0006"
        assert cmd[-2].endswith(".bam")
        assert Path(cmd[-1]) == ref
        out_dir.mkdir(parents=True, exist_ok=True)
        for ctx in ("m6A", "m4C", "5mC"):
            _write_sample_methyl_h5(
                out_dir / f"TST_BACT_CHR1-{ctx}.h5",
                chrom="TST_BACT_CHR1",
                context=ctx,
                rows_data=[(10, 18, 2, 0), (20, 15, 5, 1)],
            )
        manifest = {
            "metadata": {
                "schema_name": "goliath_extractor.extraction_manifest",
                "schema_version": "1.0.0",
                "contexts_extracted": ["m6A", "m4C", "5mC"],
            },
            "summary": {"weighted_mean_coverage": 20.0},
            "per_chromosome": {
                "TST_BACT_CHR1": {
                    "m6A": {"mean_coverage": 20.0, "sites_passing_min_cov": 2},
                    "m4C": {"mean_coverage": 20.0, "sites_passing_min_cov": 2},
                    "5mC": {"mean_coverage": 20.0, "sites_passing_min_cov": 2},
                }
            },
        }
        (out_dir / "TST-0000-0006.extraction_manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("methyl_worker.goliath_mod_extract_runner.subprocess.run", _fake_ext_subproc)
    ext_out = execute_task(
        "goliath_extractor.modbam",
        "sample.goliath_mod_extract",
        {
            "tool": "GoliathModExtract",
            "sampleId": "TST-0000-0006",
            "sampleDir": str(sample_dir),
            "referenceFasta": str(ref),
            "resolvedConfig": {"contexts": ["m6A", "m4C", "5mC"], "chromosomes": ["TST_BACT_CHR1"]},
        },
    )
    assert ext_out.output.n_h5_files == 3
    assert ext_out.output.contextsExtracted == ["m6A", "m4C", "5mC"]

    def _fake_motif_subproc(cmd, capture_output=True, text=True, check=False):
        out_dir = Path(cmd[cmd.index("-out_dir") + 1])
        write_sample_features(
            sample_dir=out_dir,
            sample_id="TST-0000-0006",
            kind="motifs",
            values={"m6A:GATC:2": 0.95, "5mC:CCWGG:2": 0.90},
            source="MojoMotifProfile",
        )
        (out_dir / "TST-0000-0006.motifs_summary.json").write_text(
            json.dumps({"n_motifs_discovered": 2, "n_known_motifs_evaluated": 2}),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("methyl_worker.goliath_motif_runner.subprocess.run", _fake_motif_subproc)
    motif_out = execute_task(
        "goliath_align.motif_profile",
        "sample.goliath_motif_profile",
        {
            "tool": "MojoMotifProfile",
            "sampleId": "TST-0000-0006",
            "sampleDir": str(sample_dir),
            "referenceFasta": str(ref),
            "resolvedConfig": {"device": "cpu", "mod_contexts": ["m6A", "m4C", "5mC"]},
        },
    )
    assert motif_out.output.n_motifs_discovered == 2
    assert Path(motif_out.output.motifsH5Path or "").is_file()

    del_out = execute_task(
        "nanopore-cleanup",
        "sample.delete_nanopore_reads",
        {
            "tool": "SampleDeleteNanoporeReads",
            "sampleId": "TST-0000-0006",
            "sampleDir": str(sample_dir),
        },
    )
    assert del_out.output.deleted is True
    assert del_out.output.n_files_removed >= 1


def test_extraction_qc_guardrails_generalized_and_cg_compat() -> None:
    cfg = ExtractionQCGuardrailConfig()
    bact_manifest = {
        "metadata": {"contexts_extracted": ["m6A", "m4C", "5mC"]},
        "summary": {"weighted_mean_coverage": 24.5},
        "per_chromosome": {
            "TST_BACT_CHR1": {"m6A": {"mean_coverage": 25.0, "sites_passing_min_cov": 100}},
            "TST_BACT_PLAS1": {"m4C": {"mean_coverage": 22.0, "sites_passing_min_cov": 40}},
        },
    }
    res = evaluate_guardrails(
        bact_manifest,
        config=cfg,
        expected_chromosomes=["TST_BACT_CHR1", "TST_BACT_PLAS1"],
        expected_contexts=["m6A", "m4C", "5mC"],
    )
    assert res["overall_pass"] is True
    assert res["metrics"]["chromosome_uniformity"]["pass"] is True

    # Missing contig should fail generalized completeness.
    res_missing = evaluate_guardrails(
        bact_manifest,
        config=cfg,
        expected_chromosomes=["TST_BACT_CHR1", "TST_BACT_PLAS1", "TST_BACT_PLAS2"],
        expected_contexts=["m6A", "m4C", "5mC"],
    )
    assert res_missing["overall_pass"] is False
    assert res_missing["metrics"]["chromosome_completeness"]["pass"] is False

    # WGBS default CG behavior stays strict (CHH cap + cpg_weighted_mean_coverage).
    wgbs_manifest = {
        "metadata": {"contexts_extracted": ["CG", "CHH"]},
        "summary": {"cpg_weighted_mean_coverage": 20.0, "chh_methylation_level": 0.10},
        "per_chromosome": {"1": {"CG": {"mean_coverage": 20.0}}},
    }
    res_wgbs = evaluate_guardrails(
        wgbs_manifest,
        config=cfg,
        expected_chromosomes=["1"],
    )
    assert res_wgbs["overall_pass"] is False
    assert res_wgbs["metrics"]["chh_methylation_level"]["pass"] is False


def test_pipeline_config_centroid_and_pair_non_cpg(tmp_path: Path) -> None:
    s1 = tmp_path / "s1"
    s2 = tmp_path / "s2"
    s1.mkdir()
    s2.mkdir()
    pcfg = ProjectConfig(
        project_name="bact_test",
        output_base=str(tmp_path / "out"),
        group1=GroupConfig(label="ctrl", sample_paths=[str(s1)]),
        group2=GroupConfig(label="treated", sample_paths=[str(s2)]),
        chromosomes=["TST_BACT_CHR1"],
        contexts=["m6A", "m4C", "5mC"],
    )
    assert pcfg.contexts == ["m6A", "m4C", "5mC"]

    mcfg = MethylCentroidConfig(
        laboratory="TST-LAB",
        disease="TST-TRAIT",
        group="ctrl",
        batch="B1",
        chrom="TST_BACT_CHR1",
        ctx="m6A",
        output_dir=str(tmp_path / "centroids"),
        add_samples=[str(s1)],
    )
    assert mcfg.ctx == "m6A"
    _write_sample_methyl_h5(
        s1 / "TST_BACT_CHR1-m6A.h5",
        chrom="TST_BACT_CHR1",
        context="m6A",
        rows_data=[(10, 19, 1, 0), (11, 2, 18, 1)],
    )
    _write_sample_methyl_h5(
        s2 / "TST_BACT_CHR1-m6A.h5",
        chrom="TST_BACT_CHR1",
        context="m6A",
        rows_data=[(10, 17, 3, 0), (11, 4, 16, 1)],
    )
    out_dir = tmp_path / "centroid_out"
    mc = MethylCentroid(
        chrom="TST_BACT_CHR1",
        ctx="m6A",
        output_dir=out_dir,
        add_samples=[str(s1), str(s2)],
        min_coverage=4,
        laboratory="TST-LAB",
        disease="TST-TRAIT",
        group="ctrl",
        batch="B1",
    )
    mc.build_centroid()
    assert (out_dir / "TST_BACT_CHR1-m6A.h5").is_file()

    from methyl_utils import MethylSample

    from typing import cast

    c_obj = cast(MethylSample, MethylSample.load_from_h5(out_dir / "TST_BACT_CHR1-m6A.h5"))
    _a1, _a2, common_pos = MethylCentroidPair.align_samples(c_obj, c_obj)
    assert list(common_pos) == [10, 11]


def test_prokaryotic_mapper_and_bacterial_enricher_preset(tmp_path: Path) -> None:
    gff3 = tmp_path / "bact.gff3"
    gff3.write_text(
        "\n".join(
            [
                "##gff-version 3",
                "TST_BACT_CHR1\tRefSeq\tCDS\t50\t350\t.\t+\t0\tID=cds-1;locus_tag=b0001;gene=thrL",
                "TST_BACT_CHR1\tRefSeq\tCDS\t1900\t1990\t.\t-\t0\tID=cds-2;locus_tag=b0002;gene=lastG",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    sp_bed = tmp_path / "sp_regions.bed"
    build_sp_regions_bed(
        gff3,
        sp_bed,
        upstream_size=250,
        downstream_size=100,
        promoter_downstream=50,
        contig_lengths={"TST_BACT_CHR1": 2000},
        circular_contigs=["TST_BACT_CHR1"],
    )
    bed_lines = sp_bed.read_text(encoding="utf-8").splitlines()
    # Gene b0001 TSS=50 on circular 2kb contig wraps into [1799, 2000) and [0, 100).
    assert any("b0001|thrL|promoter" in line and "\t1799\t2000\t" in line for line in bed_lines)
    assert any("b0002|lastG|gene_body" in line for line in bed_lines)

    bodies_bed = tmp_path / "bodies.bed"
    build_gene_bodies_bed(gff3, bodies_bed)
    assert "b0001|thrL" in bodies_bed.read_text(encoding="utf-8")

    presets = get_library_presets()
    assert "bacterial-core" in presets
    assert "DisGeNET" not in presets["bacterial-core"]
    assert "GO_Biological_Process_2023" in presets["bacterial-core"]


def test_bacterial_motif_compare_rm_gain_loss_phasevarion_and_cross_strain(
    tmp_path: Path,
) -> None:
    ctrl_dirs: List[Path] = []
    dis_dirs: List[Path] = []
    ctrl_profiles = [
        {"m6A:GATC:2": 0.95, "5mC:CCWGG:2": 0.05, "m6A:AACNNNNNNGTGC:2": 0.90, "m4C:GTAC:1": 0.85},
        {"m6A:GATC:2": 0.92, "5mC:CCWGG:2": 0.06, "m6A:AACNNNNNNGTGC:2": 0.10, "m4C:GTAC:1": 0.88},
        {"m6A:GATC:2": 0.94, "5mC:CCWGG:2": 0.04, "m6A:AACNNNNNNGTGC:2": 0.92},
    ]
    dis_profiles = [
        {"m6A:GATC:2": 0.05, "5mC:CCWGG:2": 0.94, "m6A:AACNNNNNNGTGC:2": 0.88, "m4C:GTAC:1": 0.87},
        {"m6A:GATC:2": 0.08, "5mC:CCWGG:2": 0.91, "m6A:AACNNNNNNGTGC:2": 0.12},
        {"m6A:GATC:2": 0.04, "5mC:CCWGG:2": 0.96, "m6A:AACNNNNNNGTGC:2": 0.85, "m4C:GTAC:1": 0.84},
    ]
    for i, prof in enumerate(ctrl_profiles, start=1):
        sid = f"TST-0000-000{i}"
        sdir = tmp_path / "ctrl" / sid
        sdir.mkdir(parents=True)
        write_sample_features(
            sample_dir=sdir,
            sample_id=sid,
            kind="motifs",
            values=prof,
            source="MojoMotifProfile",
        )
        ctrl_dirs.append(sdir)
    for j, prof in enumerate(dis_profiles, start=4):
        sid = f"TST-0000-000{j}"
        sdir = tmp_path / "dis" / sid
        sdir.mkdir(parents=True)
        write_sample_features(
            sample_dir=sdir,
            sample_id=sid,
            kind="motifs",
            values=prof,
            source="MojoMotifProfile",
        )
        dis_dirs.append(sdir)

    out_dir = tmp_path / "motif_compare_out"
    res = run_bacterial_motif_compare(
        output_dir=out_dir,
        control_dirs=ctrl_dirs,
        disease_dirs=dis_dirs,
        control_label="strain_a",
        disease_label="strain_b",
        config={"cross_strain_mode": True, "cv_folds": 2},
    )
    assert res["n_motifs_compared"] == 4
    assert res["n_gain_motifs"] >= 1
    assert res["n_loss_motifs"] >= 1
    assert res["n_phasevarion_motifs"] >= 1
    assert res["cross_strain_mode"] is True

    import pandas as pd

    df = pd.read_csv(res["motif_compare_csv"]).set_index("feature_id")
    assert df.loc["5mC:CCWGG:2", "rm_status"] == "gain_in_disease"
    assert df.loc["m6A:GATC:2", "rm_status"] == "loss_in_disease"
    assert df.loc["m6A:AACNNNNNNGTGC:2", "rm_status"] == "phase_variable"

    # Also verify handler execution through execute_task with a minimal project JSON.
    proj_path = tmp_path / "project.json"
    proj_path.write_text(
        json.dumps(
            {
                "project_name": "bact_motif_proj",
                "output_base": str(tmp_path / "proj_out"),
                "groups": [
                    {"label": "control", "sample_paths": [str(p) for p in ctrl_dirs]},
                    {"label": "treated", "sample_paths": [str(p) for p in dis_dirs]},
                ],
                "chromosomes": ["TST_BACT_CHR1"],
                "contexts": ["m6A", "m4C", "5mC"],
            }
        ),
        encoding="utf-8",
    )
    handler_out = execute_task(
        "bacterial-motif-compare",
        "pipeline.bacterial_motif_compare",
        {
            "tool": "BacterialMotifCompare",
            "projectPath": str(proj_path),
            "outputDir": str(tmp_path / "handler_motif_out"),
        },
    )
    assert handler_out.output.status == "ok"
    assert handler_out.output.n_motifs_compared == 4
    assert handler_out.output.feature_mode == "bacterial_motif"


def test_bacterial_natural_envelope_handler_scores_lab_query(tmp_path: Path) -> None:
    natural_dirs: List[Path] = []
    for idx, strain in enumerate(("SC419", "SC452", "SC419", "SC452")):
        sid = f"ENV_{strain}_M9_37C_{idx}"
        sdir = tmp_path / "natural" / sid
        sdir.mkdir(parents=True)
        write_sample_features(
            sample_dir=sdir,
            sample_id=sid,
            kind="motifs",
            values={
                "m6A:GATC:2": 0.90,
                "5mC:CCWGG:2": 0.91,
                "m6A:NAT_RM1:2": 0.70,
            },
            source="MojoMotifProfile",
        )
        natural_dirs.append(sdir)
    lab_id = "LAB_MG1655_WT_5kHz"
    lab_dir = tmp_path / "lab" / lab_id
    lab_dir.mkdir(parents=True)
    write_sample_features(
        sample_dir=lab_dir,
        sample_id=lab_id,
        kind="motifs",
        values={
            "m6A:GATC:2": 0.96,
            "5mC:CCWGG:2": 0.98,
            "m6A:AACNNNNNNGTGC:2": 0.92,
        },
        source="MojoMotifProfile",
    )
    proj_path = tmp_path / "envelope_project.json"
    proj_path.write_text(
        json.dumps(
            {
                "project_name": "bact_envelope_proj",
                "output_base": str(tmp_path / "proj_out"),
                "controls": {
                    "label": "laboratory_propagated",
                    "groups": [{"label": "laboratory", "sample_paths": [str(lab_dir)]}],
                },
                "diseases": {
                    "label": "environmental_natural",
                    "groups": [
                        {
                            "label": "environmental_natural",
                            "sample_paths": [str(p) for p in natural_dirs],
                        }
                    ],
                },
                "comparisons": "control_vs_each_disease",
                "chromosomes": ["TST_BACT_CHR1"],
                "contexts": ["m6A", "m4C", "5mC"],
                "regulatory": {
                    "primary_modality": "methylation",
                    "primary_analyte": "bacterial_isolate",
                },
            }
        ),
        encoding="utf-8",
    )
    handler_out = execute_task(
        "bacterial-natural-envelope",
        "pipeline.bacterial_natural_envelope",
        {
            "tool": "BacterialNaturalEnvelope",
            "projectPath": str(proj_path),
            "outputDir": str(tmp_path / "handler_envelope_out"),
        },
    )
    assert handler_out.output.status == "ok"
    assert handler_out.output.n_train == 4
    assert handler_out.output.n_query == 1
    assert handler_out.output.n_query_outside == 1
    assert handler_out.output.feature_mode == "bacterial_natural_envelope"
    assert "Not a validated two-class origin classifier" in (handler_out.output.claim_boundary or "")


def test_domain_programs_compile_and_modality_gate() -> None:
    import sys

    import importlib.util

    sys.path.insert(0, str(REPO_ROOT / "workflow_engine"))
    # Load this repository's modality_gate by path: conftest.py puts GoliathApp's workflow_engine
    # first on sys.path, so ``domain`` is the platform package and has no ``modality_gate`` module.
    gate_spec = importlib.util.spec_from_file_location(
        "goliath_omics_modality_gate", REPO_ROOT / "workflow_engine" / "domain" / "modality_gate.py"
    )
    assert gate_spec is not None and gate_spec.loader is not None
    gate = importlib.util.module_from_spec(gate_spec)
    gate_spec.loader.exec_module(gate)
    enforce_pack_pairing = gate.enforce_pack_pairing
    enforce_study_primary_analyte = gate.enforce_study_primary_analyte
    from ops.platform_compiler import compile_domain_program_file

    prep_path = REPO_ROOT / "workflow_engine/domain/fixtures/sample_prep_nanopore.program.json"
    life_path = (
        REPO_ROOT / "workflow_engine/domain/fixtures/bacterial_methylome_study_lifecycle.program.json"
    )
    envelope_path = (
        REPO_ROOT / "workflow_engine/domain/fixtures/bacterial_natural_envelope_study.program.json"
    )
    prep_res = compile_domain_program_file(prep_path, enrich_context=False)
    life_res = compile_domain_program_file(life_path, enrich_context=False)
    envelope_res = compile_domain_program_file(envelope_path, enrich_context=False)
    assert prep_res.workflow.name == "SamplePrepNanoporePipeline"
    assert life_res.workflow.name == "BacterialMethylomeStudyLifecycle"
    assert envelope_res.workflow.name == "BacterialNaturalEnvelopeStudy"

    for prog, ctx in (
        (
            prep_path,
            {
                "programPath": str(prep_path),
                "pipelineProfile": "bacterial_ont_linear_motif",
                "libraryProtocol": "nanopore_native",
                "regulatory": {
                    "primary_modality": "methylation",
                    "primary_analyte": "bacterial_isolate",
                },
            },
        ),
        (
            life_path,
            {
                "programPath": str(life_path),
                "pipelineProfile": "bacterial_ont_linear_motif",
                "regulatory": {
                    "primary_modality": "methylation",
                    "primary_analyte": "microbial_gdna",
                },
            },
        ),
        (
            envelope_path,
            {
                "programPath": str(envelope_path),
                "pipelineProfile": "bacterial_ont_natural_envelope",
                "regulatory": {
                    "primary_modality": "methylation",
                    "primary_analyte": "bacterial_isolate",
                },
            },
        ),
    ):
        del prog
        enforce_pack_pairing(ctx)
        enforce_study_primary_analyte(ctx)


def test_nanopore_security_redaction_exec_isolation_and_bam_locality(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from methyl_utils.local_align import local_align_dir, local_bam_path

    # 1) Credential redaction on empty/failed Nanopore source discovery
    s3_secret = S3FastqSource(
        bucket="synthetic-bucket",
        prefix="TST-0000-0008/",
        credentials={
            "authMode": "explicit_keys",
            "accessKeyId": "TEST_KEY_ID_SYNTH",
            "secretAccessKey": "SYNTHETIC_SECRET_VALUE_NEVER_LOG",
        },
    )
    with monkeypatch.context() as mp:
        mp.setattr("methyl_worker.nanopore_source._list_objects", lambda *_a, **_kw: [])
        with pytest.raises(RuntimeError) as exc_info:
            download_nanopore_from_source(s3_secret, tmp_path / "empty_s3")
        assert "SYNTHETIC_SECRET_VALUE_NEVER_LOG" not in str(exc_info.value)
        assert "TEST_KEY_ID_SYNTH" not in str(exc_info.value)
        assert "explicit_keys" not in str(exc_info.value)
        assert "s3://synthetic-bucket/TST-0000-0008/" in str(exc_info.value)

        az_secret = AzureFastqSource(
            account="synthacct",
            container="synthcont",
            prefix="TST-0000-0008/",
            credentials={"authMode": "account_key", "accountKey": "SYNTHETIC_ACCOUNT_KEY_NEVER_LOG"},
        )
        with pytest.raises(RuntimeError) as az_exc:
            download_nanopore_from_source(az_secret, tmp_path / "empty_az")
        assert "SYNTHETIC_ACCOUNT_KEY_NEVER_LOG" not in str(az_exc.value)
        assert "account_key" not in str(az_exc.value)
        assert "az://synthacct@synthcont/TST-0000-0008/" in str(az_exc.value)

    # 2) Task resolvedConfig cannot inject executable binaries, command templates, or Docker images
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(tmp_path / "local_tmp"))
    monkeypatch.delenv("METHYL_NANOPORE_BASECALL_CMD_TEMPLATE", raising=False)
    monkeypatch.delenv("METHYL_NANOPORE_BASECALL_IMAGE", raising=False)
    monkeypatch.delenv("METHYL_NANOPORE_BASECALL_BIN", raising=False)
    bc_dir = tmp_path / "TST-0000-0007"
    bc_dir.mkdir()
    (bc_dir / "reads.pod5").write_bytes(b"POD5")
    with pytest.raises(RuntimeError, match="basecaller plugin"):
        run_nanopore_basecall(
            sample_id="TST-0000-0007",
            sample_dir=bc_dir,
            input_json={
                "sampleId": "TST-0000-0007",
                "sampleDir": str(bc_dir),
                "resolvedConfig": {
                    "command_template": "/bin/sh -c 'echo pwned'",
                    "bin": "/bin/sh",
                    "image": "untrusted/image:latest",
                },
            },
        )

    from methyl_worker.goliath_longread_align_runner import _resolve_goliath_align_command
    from methyl_worker.goliath_mod_extract_runner import run_goliath_mod_extract
    from methyl_worker.goliath_motif_runner import run_goliath_motif_profile

    monkeypatch.delenv("GOLIATH_ALIGN_BIN", raising=False)
    monkeypatch.delenv("METHYL_METHYLGRAPHER_BIN", raising=False)
    monkeypatch.delenv("GOLIATH_ALIGN_IMAGE", raising=False)
    monkeypatch.delenv("GOLIATH_EXTRACTOR_BIN", raising=False)
    with monkeypatch.context() as mp:
        mp.setattr("methyl_worker.goliath_longread_align_runner.shutil.which", lambda _x: None)
        with pytest.raises(RuntimeError, match="GoliathAlign"):
            _resolve_goliath_align_command(
                {"goliath_align_bin": "/bin/sh", "image": "untrusted/align:latest"}
            )

        ref = _write_synthetic_ref(tmp_path / "sec_ref.fa")
        (bc_dir / "TST-0000-0007.bam").write_bytes(b"DUMMYBAM")
        mp.setattr("methyl_worker.goliath_mod_extract_runner.shutil.which", lambda _x: None)
        mp.setattr(
            "methyl_worker.goliath_mod_extract_runner._materialize_chrom_mapping",
            lambda *_a, **_kw: tmp_path / "chrom_map.tsv",
        )
        with pytest.raises(FileNotFoundError):
            # Attempted to exec DEFAULT_EXTRACTOR_CLI ("goliath-extractor"), NOT injected extractor_bin
            run_goliath_mod_extract(
                sample_id="TST-0000-0007",
                sample_dir=bc_dir,
                input_json={
                    "sampleId": "TST-0000-0007",
                    "sampleDir": str(bc_dir),
                    "referenceFasta": str(ref),
                    "resolvedConfig": {
                        "extractor_bin": "/bin/sh",
                        "contexts": ["m6A"],
                        "chromosomes": ["TST_BACT_CHR1"],
                    },
                },
            )

        mp.setattr("methyl_worker.goliath_motif_runner._resolve_goliath_align_command", _resolve_goliath_align_command)
        with pytest.raises(RuntimeError, match="GoliathAlign"):
            run_goliath_motif_profile(
                sample_id="TST-0000-0007",
                sample_dir=bc_dir,
                input_json={
                    "sampleId": "TST-0000-0007",
                    "sampleDir": str(bc_dir),
                    "referenceFasta": str(ref),
                    "resolvedConfig": {"goliath_align_bin": "/bin/sh", "image": "untrusted/img:latest"},
                },
            )

    # 3) Download handler moves .bam/.bai into local scratch (off shared sampleRoot), and validation failure drops local BAM
    pytest.importorskip("pysam")
    src_bams = tmp_path / "src_modbam"
    src_bams.mkdir()
    src_bam = src_bams / "TST-0000-0008.modbam.bam"
    _write_synthetic_bam(src_bam, coordinate_sorted=True, with_mm=True, read_len=800, n_reads=40)

    shared_work_root = tmp_path / "shared_work" / "samples" / "TST-0000-0008"
    sample_arm_dir = shared_work_root / "arms" / "nanopore"
    sample_arm_dir.mkdir(parents=True)

    dl_out = execute_task(
        "nanopore-download",
        "sample.download_nanopore_reads",
        {
            "tool": "SampleDownloadNanoporeReads",
            "sampleId": "TST-0000-0008",
            "sampleDir": str(sample_arm_dir),
            "sampleRoot": str(shared_work_root),
            "nanoporeSource": {"type": "file", "basePath": str(tmp_path), "prefix": "src_modbam"},
        },
    )
    assert dl_out.output.status == "ok"
    assert dl_out.output.inputKind == "modbam"
    # Shared work root must not retain .bam or .bai after staging to worker-local scratch
    assert list(shared_work_root.rglob("*.bam")) == []
    assert list(shared_work_root.rglob("*.bai")) == []
    scratch_root = local_align_dir("TST-0000-0008", sample_arm_dir)
    assert list(scratch_root.rglob("*.bam"))

    # Replace staged BAM with an invalid (unsorted) BAM and verify _handle_validate_mod_bam cleans scratch
    from methyl_worker.handlers.nanopore_prep import _handle_validate_mod_bam
    from methyl_worker.task_models.nanopore_prep_models import ValidateModBamTaskInput

    for existing in scratch_root.rglob("*.bam"):
        _write_synthetic_bam(existing, coordinate_sorted=False, with_mm=False, create_bai=False)
    with pytest.raises(RuntimeError, match="coordinate-sorted"):
        _handle_validate_mod_bam(
            "nanopore.validate_mod_bam",
            "sample.validate_mod_bam",
            ValidateModBamTaskInput(
                tool="SampleValidateModBam",
                sampleId="TST-0000-0008",
                sampleDir=str(sample_arm_dir),
                sampleRoot=str(shared_work_root),
            ),
        )
    assert not local_bam_path("TST-0000-0008", sample_arm_dir).exists()
    assert not scratch_root.exists()
