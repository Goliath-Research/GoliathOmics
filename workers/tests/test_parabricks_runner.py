"""Tests for Parabricks fq2bam_meth Docker runner."""

from __future__ import annotations

import os
import platform
import shlex
import shutil
import signal
import subprocess
import tarfile
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from methyl_worker import parabricks_runner as runner


def test_resolve_paired_fastqs_prefers_trimmed_outputs(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S_trim"
    sample_dir.mkdir()
    (sample_dir / "S_trim_1.fastq.gz").write_bytes(b"raw1")
    (sample_dir / "S_trim_2.fastq.gz").write_bytes(b"raw2")
    (sample_dir / "S_trim_1.trimmed.fastq.gz").write_bytes(b"t1")
    (sample_dir / "S_trim_2.trimmed.fastq.gz").write_bytes(b"t2")

    fastqs = runner.resolve_paired_fastqs(sample_dir, "S_trim")
    assert [p.name for p in fastqs] == [
        "S_trim_1.trimmed.fastq.gz",
        "S_trim_2.trimmed.fastq.gz",
    ]
    source = runner.resolve_paired_fastqs(sample_dir, "S_trim", prefer_trimmed=False)
    assert [p.name for p in source] == ["S_trim_1.fastq.gz", "S_trim_2.fastq.gz"]


def test_resolve_paired_fastqs_prefers_explicit_names(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S1"
    sample_dir.mkdir()
    (sample_dir / "S1_1.fastq.gz").write_bytes(b"r1")
    (sample_dir / "S1_2.fastq.gz").write_bytes(b"r2")
    (sample_dir / "other_1.fastq.gz").write_bytes(b"x")

    fastqs = runner.resolve_paired_fastqs(sample_dir, "S1")
    assert [p.name for p in fastqs] == ["S1_1.fastq.gz", "S1_2.fastq.gz"]


def test_resolve_paired_fastqs_recursive_glob(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S2"
    lane = sample_dir / "lane1"
    lane.mkdir(parents=True)
    (lane / "R1.fastq.gz").write_bytes(b"r1")
    (lane / "R2.fastq.gz").write_bytes(b"r2")

    fastqs = runner.resolve_paired_fastqs(sample_dir, "S2")
    assert len(fastqs) == 2


def test_resolve_paired_fastqs_skips_absolute_out_of_tree_symlink(
    tmp_path: Path,
) -> None:
    """Clara bind-mounts sampleDir as /workdir; /lambda/... symlink targets miss."""
    sample_dir = tmp_path / "S_abs"
    other = tmp_path / "outside"
    sample_dir.mkdir()
    other.mkdir()
    real = other / "S_abs_1.fastq.gz"
    real.write_bytes(b"r1")
    (other / "S_abs_2.fastq.gz").write_bytes(b"r2")
    (sample_dir / "S_abs_1.fastq.gz").symlink_to(real)
    (sample_dir / "S_abs_2.fastq.gz").symlink_to(other / "S_abs_2.fastq.gz")
    lane = sample_dir / "AN000_fcA"
    lane.mkdir()
    (lane / "S_abs_1.fastq.gz").write_bytes(b"a1")
    (lane / "S_abs_2.fastq.gz").write_bytes(b"a2")

    fastqs = runner.resolve_paired_fastqs(sample_dir, "S_abs")
    assert [p.relative_to(sample_dir).as_posix() for p in fastqs] == [
        "AN000_fcA/S_abs_1.fastq.gz",
        "AN000_fcA/S_abs_2.fastq.gz",
    ]


def test_resolve_paired_fastqs_skips_absolute_in_tree_symlink(
    tmp_path: Path,
) -> None:
    """Host resolve() stays under sampleDir; Clara still follows the absolute string."""
    sample_dir = tmp_path / "S_intree"
    lane = sample_dir / "AN000_fcA"
    lane.mkdir(parents=True)
    r1 = lane / "S_intree_1.fastq.gz"
    r2 = lane / "S_intree_2.fastq.gz"
    r1.write_bytes(b"a1")
    r2.write_bytes(b"a2")
    # Names sort before AN000 so the old resolve()+inode path would keep only these.
    (sample_dir / "0_S_intree_1.fastq.gz").symlink_to(r1.resolve())
    (sample_dir / "0_S_intree_2.fastq.gz").symlink_to(r2.resolve())

    fastqs = runner.resolve_paired_fastqs(sample_dir, "S_intree")
    assert [p.relative_to(sample_dir).as_posix() for p in fastqs] == [
        "AN000_fcA/S_intree_1.fastq.gz",
        "AN000_fcA/S_intree_2.fastq.gz",
    ]
    assert all(not p.is_symlink() for p in fastqs)


def test_resolve_paired_fastqs_keeps_relative_in_tree_symlink(
    tmp_path: Path,
) -> None:
    """CAAS-style relative links under sampleDir map to /workdir/... inside Clara."""
    sample_dir = tmp_path / "S_rel"
    blob = sample_dir / ".caas" / "download"
    blob.mkdir(parents=True)
    (blob / "S_rel_1.fastq.gz").write_bytes(b"r1")
    (blob / "S_rel_2.fastq.gz").write_bytes(b"r2")
    (sample_dir / "S_rel_1.fastq.gz").symlink_to(Path(".caas/download/S_rel_1.fastq.gz"))
    (sample_dir / "S_rel_2.fastq.gz").symlink_to(Path(".caas/download/S_rel_2.fastq.gz"))

    fastqs = runner.resolve_paired_fastqs(sample_dir, "S_rel")
    assert [p.relative_to(sample_dir).as_posix() for p in fastqs] == [
        "S_rel_1.fastq.gz",
        "S_rel_2.fastq.gz",
    ]


def test_resolve_paired_fastqs_dedups_root_hardlinks(tmp_path: Path) -> None:
    """Root hardlinks of lane FASTQs must not become a second Clara --in-fq pair."""
    sample_dir = tmp_path / "S_hl"
    lane = sample_dir / "AN000_fcA"
    lane.mkdir(parents=True)
    r1 = lane / "S_hl_1.fastq.gz"
    r2 = lane / "S_hl_2.fastq.gz"
    r1.write_bytes(b"a1")
    r2.write_bytes(b"a2")
    (sample_dir / "fc1_S_hl_1.fastq.gz").hardlink_to(r1)
    (sample_dir / "fc1_S_hl_2.fastq.gz").hardlink_to(r2)

    fastqs = runner.resolve_paired_fastqs(sample_dir, "S_hl")
    assert [p.relative_to(sample_dir).as_posix() for p in fastqs] == [
        "AN000_fcA/S_hl_1.fastq.gz",
        "AN000_fcA/S_hl_2.fastq.gz",
    ]


def test_resolve_paired_fastqs_prefers_lane_pairs_over_merged(tmp_path: Path) -> None:
    """Clara --in-fq per lane; skip vendor *_merged_* concatenations that desync."""
    sample_dir = tmp_path / "S_merge"
    sample_dir.mkdir()
    (sample_dir / "S_merge_merged_1.fastq.gz").write_bytes(b"m1")
    (sample_dir / "S_merge_merged_2.fastq.gz").write_bytes(b"m2")
    lane_a = sample_dir / "AN000_fcA"
    lane_b = sample_dir / "AN000_fcB"
    lane_a.mkdir()
    lane_b.mkdir()
    (lane_a / "S_merge_1.fastq.gz").write_bytes(b"a1")
    (lane_a / "S_merge_2.fastq.gz").write_bytes(b"a2")
    (lane_b / "S_merge_1.fastq.gz").write_bytes(b"b1")
    (lane_b / "S_merge_2.fastq.gz").write_bytes(b"b2")

    fastqs = runner.resolve_paired_fastqs(sample_dir, "S_merge")
    assert [p.relative_to(sample_dir).as_posix() for p in fastqs] == [
        "AN000_fcA/S_merge_1.fastq.gz",
        "AN000_fcA/S_merge_2.fastq.gz",
        "AN000_fcB/S_merge_1.fastq.gz",
        "AN000_fcB/S_merge_2.fastq.gz",
    ]


def test_resolve_paired_fastqs_ignores_align_arm_copies(tmp_path: Path) -> None:
    """Root sampleDir must not feed Clara extra pairs from aligner leaves."""
    sample_dir = tmp_path / "S_arm"
    sample_dir.mkdir()
    (sample_dir / "S_arm_1.fastq.gz").write_bytes(b"r1")
    (sample_dir / "S_arm_2.fastq.gz").write_bytes(b"r2")
    arm = sample_dir / "align.linear.parabricks"
    arm.mkdir()
    (arm / "S_arm_1.fastq.gz").write_bytes(b"a1")
    (arm / "S_arm_2.fastq.gz").write_bytes(b"a2")
    (arm / "S_arm_1.trimmed.fastq.gz").write_bytes(b"t1")
    (arm / "S_arm_2.trimmed.fastq.gz").write_bytes(b"t2")

    fastqs = runner.resolve_paired_fastqs(sample_dir, "S_arm")
    assert [p.name for p in fastqs] == ["S_arm_1.fastq.gz", "S_arm_2.fastq.gz"]
    assert all(p.parent == sample_dir for p in fastqs)


def test_resolve_paired_fastqs_from_align_leaf_uses_sample_root(tmp_path: Path) -> None:
    """Align sampleDir is the leaf; downloaded reads stay on the sample root."""
    root = tmp_path / "S_root"
    arm = root / "align.linear.parabricks"
    arm.mkdir(parents=True)
    (root / "S_root_1.fastq.gz").write_bytes(b"r1")
    (root / "S_root_2.fastq.gz").write_bytes(b"r2")
    (arm / "S_root_1.fastq.gz").write_bytes(b"copy1")
    (arm / "S_root_2.fastq.gz").write_bytes(b"copy2")

    fastqs = runner.resolve_paired_fastqs(arm, "S_root")
    assert [p.read_bytes() for p in fastqs] == [b"r1", b"r2"]
    assert all(p.parent == root for p in fastqs)


def test_resolve_paired_fastqs_prefers_demux_products_in_align_leaf(tmp_path: Path) -> None:
    root = tmp_path / "S_demux"
    arm = root / "align.linear.parabricks"
    arm.mkdir(parents=True)
    (root / "S_demux_R1.fastq.gz").write_bytes(b"mux1")
    (root / "S_demux_R2.fastq.gz").write_bytes(b"mux2")
    (root / "S_demux_1.trimmed.fastq.gz").write_bytes(b"t1")
    (root / "S_demux_2.trimmed.fastq.gz").write_bytes(b"t2")
    (arm / "S_demux_demux_R1.fastq.gz").write_bytes(b"d1")
    (arm / "S_demux_demux_R2.fastq.gz").write_bytes(b"d2")

    fastqs = runner.resolve_paired_fastqs(arm, "S_demux")
    assert [p.read_bytes() for p in fastqs] == [b"d1", b"d2"]
    trimmed = runner.resolve_paired_fastqs(arm, "S_demux", prefer_demux=False)
    assert [p.read_bytes() for p in trimmed] == [b"t1", b"t2"]
    source = runner.resolve_paired_fastqs(
        arm, "S_demux", prefer_demux=False, prefer_trimmed=False
    )
    assert [p.read_bytes() for p in source] == [b"mux1", b"mux2"]


def test_resolve_paired_fastqs_falls_back_to_align_leaf_when_root_empty(tmp_path: Path) -> None:
    arm = tmp_path / "S_only" / "align.pangenome.parabricks"
    arm.mkdir(parents=True)
    (arm / "S_only_1.fastq.gz").write_bytes(b"a")
    (arm / "S_only_2.fastq.gz").write_bytes(b"b")

    fastqs = runner.resolve_paired_fastqs(arm, "S_only")
    assert [p.parent for p in fastqs] == [arm, arm]


def test_resolve_paired_fastqs_wrong_count(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S3"
    sample_dir.mkdir()
    (sample_dir / "only.fastq.gz").write_bytes(b"r1")

    with pytest.raises(RuntimeError, match="found 1"):
        runner.resolve_paired_fastqs(sample_dir, "S3")


def test_resolve_paired_fastqs_even_unparsed_names(tmp_path: Path) -> None:
    """Clara --in-fq accepts even unparsed FASTQs as sequential R1/R2 pairs."""
    sample_dir = tmp_path / "S_even"
    sample_dir.mkdir()
    (sample_dir / "flowcellA.fastq.gz").write_bytes(b"r1")
    (sample_dir / "flowcellB.fastq.gz").write_bytes(b"r2")

    fastqs = runner.resolve_paired_fastqs(sample_dir, "S_even")
    assert [p.name for p in fastqs] == ["flowcellA.fastq.gz", "flowcellB.fastq.gz"]


def test_resolve_paired_fastqs_two_r1s_do_not_pair(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S_two_r1"
    sample_dir.mkdir()
    (sample_dir / "laneA_1.fastq.gz").write_bytes(b"a")
    (sample_dir / "laneB_1.fastq.gz").write_bytes(b"b")

    with pytest.raises(RuntimeError, match="Incomplete FASTQ mate group"):
        runner.resolve_paired_fastqs(sample_dir, "S_two_r1")


def test_resolve_paired_fastqs_r1_plus_unparsed_does_not_pair(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S_mix"
    sample_dir.mkdir()
    (sample_dir / "sample_R1.fastq.gz").write_bytes(b"r1")
    (sample_dir / "orphan.fastq.gz").write_bytes(b"x")

    with pytest.raises(RuntimeError, match="Incomplete FASTQ mate group"):
        runner.resolve_paired_fastqs(sample_dir, "S_mix")


def test_resolve_paired_fastqs_restores_from_download_caas(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S_caas"
    sample_dir.mkdir()
    key = sample_dir / ".caas" / "sample_download_fastq" / "abc123"
    key.mkdir(parents=True)
    (key / "S_caas_1.fastq.gz").write_bytes(b"r1")
    (key / "S_caas_2.fastq.gz").write_bytes(b"r2")
    (key / "manifest.json").write_text(
        '{"schema_version":"1.2","action_name":"sample.download_fastq",'
        '"result_code":0,"artifacts":[],"task_output":{"fastqFiles":[]}}',
        encoding="utf-8",
    )

    fastqs = runner.resolve_paired_fastqs(sample_dir, "S_caas")
    assert len(fastqs) == 2
    assert all(p.is_file() for p in fastqs)
    assert {p.name for p in fastqs} == {"S_caas_1.fastq.gz", "S_caas_2.fastq.gz"}
    assert all(".caas" not in p.parts for p in fastqs)


def test_resolve_paired_fastqs_multiple_lane_pairs(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S_lanes"
    lane_a = sample_dir / "AN000_flowcellA"
    lane_b = sample_dir / "AN000_flowcellB"
    lane_a.mkdir(parents=True)
    lane_b.mkdir(parents=True)
    (lane_a / "S_lanes_1.fastq.gz").write_bytes(b"a1")
    (lane_a / "S_lanes_2.fastq.gz").write_bytes(b"a2")
    (lane_b / "S_lanes_1.fastq.gz").write_bytes(b"b1")
    (lane_b / "S_lanes_2.fastq.gz").write_bytes(b"b2")

    fastqs = runner.resolve_paired_fastqs(sample_dir, "S_lanes")
    assert len(fastqs) == 4
    assert [p.name for p in fastqs] == [
        "S_lanes_1.fastq.gz",
        "S_lanes_2.fastq.gz",
        "S_lanes_1.fastq.gz",
        "S_lanes_2.fastq.gz",
    ]
    assert {p.parent.name for p in fastqs} == {"AN000_flowcellA", "AN000_flowcellB"}


def test_resolve_paired_fastqs_r_separator_distinct_from_bare_underscore(
    tmp_path: Path,
) -> None:
    sample_dir = tmp_path / "S_sep"
    sample_dir.mkdir()
    (sample_dir / "sample_1.fastq.gz").write_bytes(b"u1")
    (sample_dir / "sample_2.fastq.gz").write_bytes(b"u2")
    (sample_dir / "sample_R1.fastq.gz").write_bytes(b"r1")
    (sample_dir / "sample_R2.fastq.gz").write_bytes(b"r2")

    fastqs = runner.resolve_paired_fastqs(sample_dir, "S_sep")
    assert [p.name for p in fastqs] == [
        "sample_1.fastq.gz",
        "sample_2.fastq.gz",
        "sample_R1.fastq.gz",
        "sample_R2.fastq.gz",
    ]


def test_resolve_paired_fastqs_illumina_segments_are_distinct_pairs(
    tmp_path: Path,
) -> None:
    sample_dir = tmp_path / "S_seg"
    sample_dir.mkdir()
    (sample_dir / "sample_R1_001.fastq.gz").write_bytes(b"a1")
    (sample_dir / "sample_R2_001.fastq.gz").write_bytes(b"a2")
    (sample_dir / "sample_R1_002.fastq.gz").write_bytes(b"b1")
    (sample_dir / "sample_R2_002.fastq.gz").write_bytes(b"b2")

    fastqs = runner.resolve_paired_fastqs(sample_dir, "S_seg")
    assert [p.name for p in fastqs] == [
        "sample_R1_001.fastq.gz",
        "sample_R2_001.fastq.gz",
        "sample_R1_002.fastq.gz",
        "sample_R2_002.fastq.gz",
    ]


def test_resolve_paired_fastqs_duplicate_mate_raises(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S_dup"
    sample_dir.mkdir()
    (sample_dir / "sample_1.fastq.gz").write_bytes(b"gz")
    (sample_dir / "sample_1.fastq").write_bytes(b"plain")
    (sample_dir / "sample_2.fastq.gz").write_bytes(b"r2")

    with pytest.raises(RuntimeError, match="Duplicate FASTQ mate 1"):
        runner.resolve_paired_fastqs(sample_dir, "S_dup")


def test_build_docker_command_multiple_in_fq_pairs(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S_multi"
    lane_a = sample_dir / "laneA"
    lane_b = sample_dir / "laneB"
    lane_a.mkdir(parents=True)
    lane_b.mkdir(parents=True)
    ref = tmp_path / "genomes" / "genome.fa"
    ref.parent.mkdir(parents=True)
    ref.write_text(">ref\n")
    fqs = [
        lane_a / "S_multi_1.fastq.gz",
        lane_a / "S_multi_2.fastq.gz",
        lane_b / "S_multi_1.fastq.gz",
        lane_b / "S_multi_2.fastq.gz",
    ]
    for path in fqs:
        path.write_bytes(b"x")

    cfg = runner.ParabricksConfig(
        image="nvcr.io/nvidia/clara/clara-parabricks:4.6.0-1",
        gpu_flags=("--gpus", "all"),
        bwa_threads=8,
        extra_docker_args=(),
        cleanup_tmp=True,
        engine="parabricks",
        align_device="auto",
    )
    paths = runner._resolve_paths(sample_dir, "S_multi", ref)
    with patch.object(runner, "_docker_bin", return_value="/usr/bin/docker"):
        cmd = runner._build_docker_command(cfg, paths, fqs)

    assert cmd.count("--in-fq") == 2
    first = cmd.index("--in-fq")
    second = cmd.index("--in-fq", first + 1)
    assert cmd[first + 1] == "/workdir/laneA/S_multi_1.fastq.gz"
    assert cmd[first + 2] == "/workdir/laneA/S_multi_2.fastq.gz"
    assert cmd[second + 1] == "/workdir/laneB/S_multi_1.fastq.gz"
    assert cmd[second + 2] == "/workdir/laneB/S_multi_2.fastq.gz"


def test_build_docker_command_mounts_and_flags(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S4"
    sample_dir.mkdir()
    ref = tmp_path / "genomes" / "genome.fa"
    ref.parent.mkdir(parents=True)
    ref.write_text(">ref\n")

    cfg = runner.ParabricksConfig(
        image="nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1",
        gpu_flags=("--gpus", "all"),
        bwa_threads=8,
        extra_docker_args=(),
        cleanup_tmp=True,
        engine="parabricks",
        align_device="auto",
    )
    paths = runner._resolve_paths(sample_dir, "S4", ref)
    fq1 = sample_dir / "S4_1.fastq.gz"
    fq2 = sample_dir / "S4_2.fastq.gz"
    fq1.write_bytes(b"1")
    fq2.write_bytes(b"2")

    with patch.object(runner, "_docker_bin", return_value="/usr/bin/docker"):
        cmd = runner._build_docker_command(cfg, paths, [fq1, fq2])

    joined = " ".join(cmd)
    assert "/usr/bin/docker run --rm --gpus all" in joined
    assert cmd[cmd.index("--name") + 1] == runner._docker_container_name(paths)
    assert f"{sample_dir.resolve()}:/workdir" in cmd
    assert f"{ref.parent.resolve()}:/genomes:ro" in cmd
    assert cmd[cmd.index(cfg.image) - 2 : cmd.index(cfg.image)] == ["--entrypoint", "sh"]
    assert "umask 000" in " ".join(cmd)
    assert "pbrun" in cmd
    assert "fq2bam_meth" in cmd
    assert "--in-fq" in cmd
    idx = cmd.index("--in-fq")
    assert cmd[idx + 1] == "/workdir/S4_1.fastq.gz"
    assert cmd[idx + 2] == "/workdir/S4_2.fastq.gz"
    assert "--out-bam=/bamdir/S4.bam" in cmd
    assert f"{paths.bam_path.parent.resolve()}:/bamdir" in cmd
    assert not paths.bam_path.is_relative_to(sample_dir)
    assert "--out-qc-metrics-dir=/outputdir/S4.qc-metrics" in cmd
    assert "--bwa-cpu-thread-pool=8" in cmd
    assert "--gpusort" in cmd
    assert "--gpuwrite" in cmd


def test_idempotent_skip_when_bam_and_qc_tar_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(tmp_path / "local"))
    sample_dir = tmp_path / "S5"
    sample_dir.mkdir()
    ref = tmp_path / "genome.fa"
    ref.write_text(">ref\n")
    local_bam = runner.local_bam_path("S5", sample_dir)
    local_bam.parent.mkdir(parents=True)
    local_bam.write_bytes(b"BAM")
    (sample_dir / "S5.qc-metrics.tar").write_bytes(b"TAR")

    with patch.dict(
        "os.environ",
        {"METHYL_PARABRICKS_IMAGE": "nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1"},
    ):
        with patch("methyl_worker.parabricks_runner.subprocess.run") as mock_run:
            out = runner.run_fq2bam_meth(
                sample_id="S5",
                sample_dir=sample_dir,
                reference_fasta=ref,
            )

    docker_calls = [
        c
        for c in mock_run.call_args_list
        if c.args and any("docker" in str(x) or "pbrun" in str(x) for x in c.args[0])
    ]
    assert not docker_calls
    assert out["bamPath"] == str(local_bam)
    assert not (sample_dir / "S5.bam").exists()
    assert out["qcMetricsTar"] == str(sample_dir / "S5.qc-metrics.tar")


def _assert_tmp_other_writable(path: Path) -> None:
    assert path.is_dir()
    assert path.stat().st_mode & 0o002, oct(path.stat().st_mode)


def test_reset_tmp_clears_leftover_children(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local = tmp_path / "local-pb"
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(local))
    sample_dir = tmp_path / "S_tmp"
    sample_dir.mkdir()
    ref = tmp_path / "genome.fa"
    ref.write_text(">ref\n")
    paths = runner._resolve_paths(sample_dir, "S_tmp", ref)
    assert paths.tmp_dir.is_relative_to(local)
    assert not paths.tmp_dir.is_relative_to(sample_dir)
    leftover = paths.tmp_dir / "ALLU26WX"
    leftover.mkdir(parents=True)
    (leftover / "stale").write_text("x")

    runner._reset_tmp(paths)

    assert not leftover.exists()
    assert list(paths.tmp_dir.iterdir()) == []
    _assert_tmp_other_writable(paths.tmp_dir)


def test_reset_tmp_opens_fresh_dir_for_align_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(tmp_path / "local-pb"))
    sample_dir = tmp_path / "S_fresh"
    sample_dir.mkdir()
    ref = tmp_path / "genome.fa"
    ref.write_text(">ref\n")
    paths = runner._resolve_paths(sample_dir, "S_fresh", ref)

    runner._reset_tmp(paths)

    _assert_tmp_other_writable(paths.tmp_dir)


def test_reset_tmp_keeps_other_writable_leftover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(tmp_path / "local-pb"))
    sample_dir = tmp_path / "S_keep"
    sample_dir.mkdir()
    ref = tmp_path / "genome.fa"
    ref.write_text(">ref\n")
    paths = runner._resolve_paths(sample_dir, "S_keep", ref)
    paths.tmp_dir.mkdir(parents=True)
    paths.tmp_dir.chmod(0o777)
    inode = paths.tmp_dir.stat().st_ino
    leftover = paths.tmp_dir / "ALLU26WX"
    leftover.mkdir()

    runner._reset_tmp(paths)

    assert paths.tmp_dir.stat().st_ino == inode
    assert not leftover.exists()
    _assert_tmp_other_writable(paths.tmp_dir)


def test_package_qc_metrics_dir_to_tar(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S6"
    sample_dir.mkdir()
    ref = tmp_path / "genome.fa"
    ref.write_text(">ref\n")
    paths = runner._resolve_paths(sample_dir, "S6", ref)
    paths.qc_metrics_dir.mkdir()
    (paths.qc_metrics_dir / "metrics.txt").write_text("ok")

    tar_path = runner._package_qc_metrics(paths)
    assert tar_path is not None
    assert tar_path.is_file()

    with tarfile.open(tar_path, "r") as tar:
        names = tar.getnames()
    assert any(name.endswith("metrics.txt") for name in names)


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker not on PATH")
def test_run_fq2bam_meth_invokes_docker(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S7"
    sample_dir.mkdir()
    ref = tmp_path / "genome.fa"
    ref.write_text(">ref\n")
    for path in runner.bwameth_c2t_index_paths(ref):
        path.write_bytes(b"")
    (sample_dir / "S7_1.fastq.gz").write_bytes(b"1")
    (sample_dir / "S7_2.fastq.gz").write_bytes(b"2")

    class _RmProc:
        """``subprocess.run`` for ``docker rm`` uses ``Popen`` as a context manager."""

        def __init__(self, args: list[str]) -> None:
            self.args = args
            self.returncode = 0
            self.stdout = ""
            self.stderr = ""

        def communicate(self, input=None, timeout=None):
            return "", ""

        def poll(self):
            return self.returncode

        def kill(self) -> None:
            self.returncode = -9

        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> bool:
            return False

    class _AlignProc:
        def __init__(self, cmd, **kwargs):
            assert kwargs.get("start_new_session") is True
            self.returncode = 0
            self.stdout = None
            self.stderr = None
            bam = runner.local_bam_path("S7", sample_dir)
            qc_dir = sample_dir / "S7.qc-metrics"
            qc_dir.mkdir()
            (qc_dir / "summary.txt").write_text("qc")
            bam.write_bytes(b"BAM")

        def communicate(self, timeout=None):
            return "ok", ""

    removed: list[str] = []
    # h5py's first import asks platform.processor(), which spawns uname.
    # Cache that before Popen is patched so this stub never has to run it.
    platform.processor()

    def fake_popen(cmd, **kwargs):
        argv = list(cmd)
        exe = Path(argv[0]).name if argv else ""
        if exe == "docker" and len(argv) >= 2 and argv[1] == "rm":
            removed.append(argv[-1])
            return _RmProc(argv)
        if exe == "docker" and len(argv) >= 2 and argv[1] == "run":
            return _AlignProc(cmd, **kwargs)
        raise AssertionError(f"unexpected subprocess: {argv}")

    with patch.dict(
        "os.environ",
        {
            "METHYL_PARABRICKS_IMAGE": "nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1",
            "METHYL_PARABRICKS_MODE": "docker",
            "METHYL_LOCAL_TMP": str(tmp_path / "local"),
        },
    ):
        with patch("methyl_worker.capabilities._gpu_available", return_value=True):
            with patch("methyl_worker.parabricks_runner.subprocess.Popen", side_effect=fake_popen):
                out = runner.run_fq2bam_meth(
                    sample_id="S7",
                    sample_dir=sample_dir,
                    reference_fasta=ref,
                )

    assert removed and removed[0].startswith("methyl-pb-")

    local_bam = tmp_path / "local" / "bam"
    assert str(out["bamPath"]).startswith(str(local_bam))
    assert not (sample_dir / "S7.bam").exists()
    assert out["qcMetricsTar"] == str(sample_dir / "S7.qc-metrics.tar")


def test_build_mojo_fq2bam_docker_command(tmp_path: Path) -> None:
    sample_dir = tmp_path / "S8"
    sample_dir.mkdir()
    ref = tmp_path / "genomes" / "genome.fa"
    ref.parent.mkdir(parents=True)
    ref.write_text(">ref\n")
    cfg = runner.ParabricksConfig(
        image="goliath/methylgrapher:1.70-mojo-rocm",
        gpu_flags=("--device=/dev/kfd",),
        bwa_threads=8,
        extra_docker_args=(),
        cleanup_tmp=True,
        engine="mojo",
        align_device="amd",
    )
    paths = runner._resolve_paths(sample_dir, "S8", ref)
    fq1 = sample_dir / "S8_1.fastq.gz"
    fq2 = sample_dir / "S8_2.fastq.gz"
    fq1.write_bytes(b"1")
    fq2.write_bytes(b"2")

    with patch.object(runner, "_docker_bin", return_value="/usr/bin/docker"):
        cmd = runner._build_docker_command(cfg, paths, [fq1, fq2])

    assert "MojoFq2bamMeth" in cmd
    assert cmd[cmd.index("--name") + 1] == runner._docker_container_name(paths)
    assert "pbrun" not in cmd
    assert "-device" in cmd
    assert "amd" in cmd
    assert cfg.image in cmd
    assert "--entrypoint" in cmd
    assert "umask 000" in " ".join(cmd)


def test_resolve_mojo_engine_defaults_image(tmp_path: Path) -> None:
    cfg = runner.resolve_parabricks_config(
        input_json={"resolvedConfig": {"engine": "mojo", "align_device": "auto", "bwa_threads": 4}}
    )
    assert cfg.engine == "mojo"
    assert cfg.align_device == "auto"
    assert cfg.image == "ghcr.io/goliath-research/goliath-worker:latest"
    assert cfg.bwa_threads == 4


def test_resolve_parabricks_defaults_to_mojo_and_forwards_library_protocol(tmp_path: Path) -> None:
    with patch.dict("os.environ", {"METHYL_PARABRICKS_ENGINE": ""}, clear=False):
        import os

        os.environ.pop("METHYL_PARABRICKS_ENGINE", None)
        cfg = runner.resolve_parabricks_config(
            input_json={
                "actionConfig": {
                    "sample_prep": {"library_protocol": "wgbs_linear"},
                }
            }
        )
    assert cfg.engine == "mojo"
    assert cfg.image == "ghcr.io/goliath-research/goliath-worker:latest"
    assert cfg.library_protocol == "wgbs_linear"

    sample_dir = tmp_path / "S9"
    sample_dir.mkdir()
    ref = tmp_path / "genomes" / "genome.fa"
    ref.parent.mkdir(parents=True)
    ref.write_text(">ref\n")
    fq1 = sample_dir / "S9_1.fastq.gz"
    fq2 = sample_dir / "S9_2.fastq.gz"
    fq1.write_bytes(b"1")
    fq2.write_bytes(b"2")
    paths = runner._resolve_paths(sample_dir, "S9", ref)
    with patch.object(runner, "_docker_bin", return_value="/usr/bin/docker"):
        cmd = runner._build_docker_command(cfg, paths, [fq1, fq2])
    assert "-library_protocol" in cmd
    assert cmd[cmd.index("-library_protocol") + 1] == "wgbs_linear"
    assert "METHYLGRAPHER_LIBRARY_PROTOCOL=wgbs_linear" in cmd


def test_collectmultiplemetrics_ignores_mojo_methylgrapher_resolved_config() -> None:
    """WGBS Mojo align resolvedConfig must not put pbrun in the Mojo image."""
    clara = "nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1"
    with patch.dict(
        "os.environ",
        {"METHYL_PARABRICKS_IMAGE": clara, "METHYL_PARABRICKS_GPU_FLAGS": "--gpus all"},
        clear=False,
    ):
        cfg = runner.resolve_collectmultiplemetrics_config(
            input_json={
                "resolvedConfig": {
                    "engine": "mojo",
                    "image": "goliath/methylgrapher:1.70-mojo",
                    "align_engine": "gpu_giraffe",
                }
            }
        )
    assert cfg.engine == "parabricks"
    assert cfg.image == clara
    assert "methylgrapher" not in cfg.image


def test_resolve_mojo_cpu_has_no_gpu_flags(tmp_path: Path) -> None:
    """align_device=cpu must not inject --gpus all (breaks hosts without NVIDIA CTK)."""
    with patch.dict(
        "os.environ",
        {"METHYL_PARABRICKS_GPU_FLAGS": "--gpus all", "METHYL_MOJO_GPU_FLAGS": ""},
        clear=False,
    ):
        # Explicit empty METHYL_MOJO_GPU_FLAGS wins for cpu; Clara env must not apply.
        cfg = runner.resolve_parabricks_config(
            input_json={"resolvedConfig": {"engine": "mojo", "align_device": "cpu"}}
        )
    assert cfg.engine == "mojo"
    assert cfg.align_device == "cpu"
    assert cfg.gpu_flags == ()

    with patch.dict(
        "os.environ",
        {"METHYL_PARABRICKS_GPU_FLAGS": "--gpus all"},
        clear=False,
    ):
        # When METHYL_MOJO_GPU_FLAGS unset, cpu default is still empty (not --gpus all).
        import os

        os.environ.pop("METHYL_MOJO_GPU_FLAGS", None)
        cfg2 = runner.resolve_parabricks_config(
            input_json={"resolvedConfig": {"engine": "mojo", "align_device": "cpu"}}
        )
    assert cfg2.gpu_flags == ()


def test_resolve_parabricks_from_project_action_config(tmp_path: Path) -> None:
    import json

    project = tmp_path / "project.json"
    project.write_text(
        json.dumps(
            {
                "project_name": "test",
                "output_base": str(tmp_path / "out"),
                "chromosomes": ["1"],
                "contexts": ["CG"],
                "group1": {"label": "g1", "sample_paths": [str(tmp_path / "s.csv")]},
                "group2": {"label": "g2", "sample_paths": [str(tmp_path / "s.csv")]},
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "s.csv").write_text("S1\n")

    cfg = runner.resolve_parabricks_config(
        project_path=project,
        input_json={
            "actionConfig": {
                "parabricks": {
                    "image": "custom/parabricks:1.0",
                    "bwa_threads": 4,
                }
            }
        },
    )
    assert cfg.image == "custom/parabricks:1.0"
    assert cfg.bwa_threads == 4


def test_use_host_pbrun_auto_when_on_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("METHYL_PARABRICKS_MODE", raising=False)
    monkeypatch.delenv("METHYL_PBRUN_BIN", raising=False)
    monkeypatch.setattr(runner.shutil, "which", lambda name: "/usr/bin/pbrun" if name == "pbrun" else None)
    assert runner.use_host_pbrun() is True


def test_use_host_pbrun_docker_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("METHYL_PARABRICKS_MODE", "docker")
    monkeypatch.delenv("METHYL_PBRUN_BIN", raising=False)
    monkeypatch.setattr(runner.shutil, "which", lambda name: "/usr/bin/pbrun" if name == "pbrun" else None)
    assert runner.use_host_pbrun() is False


def test_host_pbrun_fq2bam_meth_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("METHYL_PARABRICKS_MODE", "host")
    monkeypatch.delenv("METHYL_PBRUN_BIN", raising=False)
    monkeypatch.setattr(runner.shutil, "which", lambda name: "/usr/bin/pbrun" if name == "pbrun" else None)
    sample = tmp_path / "s"
    sample.mkdir()
    fq1 = sample / "s_R1.fastq.gz"
    fq2 = sample / "s_R2.fastq.gz"
    fq1.write_bytes(b"x")
    fq2.write_bytes(b"y")
    ref = tmp_path / "ref.fa"
    ref.write_text(">1\nACGT\n", encoding="utf-8")
    cfg = runner.ParabricksConfig(
        image="host-pbrun",
        gpu_flags=(),
        bwa_threads=8,
        extra_docker_args=(),
        cleanup_tmp=True,
        engine="parabricks",
    )
    paths = runner._resolve_paths(sample, "s", ref)
    cmd = runner._build_host_fq2bam_meth_command(cfg, paths, [fq1, fq2])
    assert cmd[0] == "/usr/bin/pbrun"
    assert "fq2bam_meth" in cmd
    assert any(str(ref) in a for a in cmd)
    assert "docker" not in cmd


def test_collectmultiplemetrics_host_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("METHYL_PARABRICKS_MODE", "host")
    monkeypatch.delenv("METHYL_PBRUN_BIN", raising=False)
    monkeypatch.setattr(runner.shutil, "which", lambda name: "/usr/bin/pbrun" if name == "pbrun" else None)
    sample = tmp_path / "s"
    sample.mkdir()
    ref = tmp_path / "ref.fa"
    ref.write_text(">1\nACGT\n", encoding="utf-8")
    bam = sample / "s.bam"
    bam.write_bytes(b"BAM")
    paths = runner._resolve_paths(sample, "s", ref)
    cfg = runner.ParabricksConfig(
        image="host-pbrun",
        gpu_flags=("--gpus", "all"),
        bwa_threads=4,
        extra_docker_args=(),
        cleanup_tmp=True,
        engine="parabricks",
    )
    cmd = runner.build_collectmultiplemetrics_command(cfg, paths, ref)
    assert cmd[:2] == ["/usr/bin/pbrun", "collectmultiplemetrics"]
    assert all(a != "docker" for a in cmd)


def test_use_host_pbrun_falls_back_to_image_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pbrun = tmp_path / "pbrun"
    pbrun.write_text("#!/bin/sh\n", encoding="utf-8")
    pbrun.chmod(0o755)
    monkeypatch.delenv("METHYL_PBRUN_BIN", raising=False)
    monkeypatch.setenv("METHYL_PARABRICKS_MODE", "host")
    monkeypatch.setattr(runner.shutil, "which", lambda _name: None)
    monkeypatch.setattr(runner, "_DEFAULT_PBRUN", pbrun)
    assert runner.resolve_pbrun() == str(pbrun)
    assert runner.use_host_pbrun() is True
    sample = tmp_path / "s"
    sample.mkdir()
    ref = tmp_path / "ref.fa"
    ref.write_text(">1\nACGT\n", encoding="utf-8")
    paths = runner._resolve_paths(sample, "s", ref)
    cfg = runner.ParabricksConfig(
        image="host-pbrun",
        gpu_flags=(),
        bwa_threads=4,
        extra_docker_args=(),
        cleanup_tmp=True,
        engine="parabricks",
    )
    cmd = runner.build_collectmultiplemetrics_command(cfg, paths, ref)
    assert cmd[0] == str(pbrun)

    custom = tmp_path / "custom-pbrun"
    custom.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("METHYL_PBRUN_BIN", str(custom))
    monkeypatch.setattr(runner, "_DEFAULT_PBRUN", tmp_path / "missing")
    assert runner.resolve_pbrun() == str(custom)
    assert runner.use_host_pbrun() is True

    monkeypatch.delenv("METHYL_PBRUN_BIN")
    with pytest.raises(RuntimeError, match="pbrun is not on PATH"):
        runner.use_host_pbrun()


def test_use_host_methylgrapher_auto_when_on_path(tmp_path, monkeypatch):
    from methyl_worker import parabricks_runner as runner

    fake = tmp_path / "methylGrapher"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{__import__('os').environ.get('PATH','')}")
    monkeypatch.delenv("METHYL_METHYLGRAPHER_MODE", raising=False)
    assert runner.use_host_methylgrapher() is True
    monkeypatch.setenv("METHYL_METHYLGRAPHER_MODE", "docker")
    assert runner.use_host_methylgrapher() is False


def test_host_mojo_fq2bam_meth_command(tmp_path, monkeypatch):
    from methyl_worker.parabricks_runner import (
        ParabricksConfig,
        ParabricksPaths,
        _build_host_mojo_fq2bam_meth_command,
    )

    monkeypatch.setenv("METHYL_METHYLGRAPHER_BIN", "methylGrapher")
    sample = tmp_path / "s"
    sample.mkdir()
    fq1 = sample / "a_R1.fastq.gz"
    fq2 = sample / "a_R2.fastq.gz"
    fq1.write_bytes(b"")
    fq2.write_bytes(b"")
    ref = tmp_path / "ref.fa"
    ref.write_text(">c\nACGT\n", encoding="utf-8")
    paths = ParabricksPaths(
        sample_id="a",
        sample_dir=sample,
        reference_fasta=ref,
        bam_path=sample / "a.bam",
        qc_metrics_dir=sample / "a.qc-metrics",
        dedup_metrics=sample / "a.dedup.txt",
        log_path=sample / "a.log",
        tmp_dir=sample / "tmp",
        metrics_json=sample / "a.json",
        qc_metrics_tar=sample / "a.qc-metrics.tar",
    )
    cfg = ParabricksConfig(
        image="unused",
        gpu_flags=(),
        bwa_threads=4,
        extra_docker_args=(),
        cleanup_tmp=True,
        engine="mojo",
        align_device="nvidia",
        write_methylation_tags=True,
    )
    cmd = _build_host_mojo_fq2bam_meth_command(cfg, paths, [fq1, fq2])
    assert cmd[0] == "methylGrapher"
    assert cmd[1] == "MojoFq2bamMeth"
    assert "-fq1" in cmd and str(fq1.resolve()) in cmd


def test_pbrun_tmp_dir_stays_off_sample_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local = tmp_path / "scratch"
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(local))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "ignored-tmp"))
    sample_dir = tmp_path / "align.linear.parabricks"
    sample_dir.mkdir()
    ref = tmp_path / "ref.fa"
    ref.write_text(">1\nAC\n", encoding="utf-8")
    paths = runner._resolve_paths(sample_dir, "S_1", ref)
    again = runner._resolve_paths(sample_dir, "S_1", ref)
    assert paths.tmp_dir == again.tmp_dir
    assert paths.tmp_dir.is_relative_to(local)
    assert not paths.tmp_dir.is_relative_to(sample_dir)
    assert paths.tmp_dir.name.startswith("S_1-")
    other = tmp_path / "other-sample"
    other.mkdir()
    assert runner._resolve_paths(other, "S_1", ref).tmp_dir != paths.tmp_dir

    monkeypatch.delenv("METHYL_LOCAL_TMP")
    monkeypatch.setenv("TMPDIR", str(tmp_path / "system-tmp"))
    via_tmpdir = runner._resolve_paths(sample_dir, "S_1", ref)
    assert via_tmpdir.tmp_dir.is_relative_to(tmp_path / "system-tmp" / "methyl-pb")

    monkeypatch.delenv("TMPDIR")
    default = runner._local_pbrun_tmp_root()
    assert default == runner._DEFAULT_PB_TMP_ROOT


def test_docker_fq2bam_tmp_dir_is_local_bind_mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local = tmp_path / "scratch"
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(local))
    sample_dir = tmp_path / "S4"
    sample_dir.mkdir()
    ref = tmp_path / "genomes" / "genome.fa"
    ref.parent.mkdir(parents=True)
    ref.write_text(">ref\n", encoding="utf-8")
    cfg = runner.ParabricksConfig(
        image="nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1",
        gpu_flags=("--gpus", "all"),
        bwa_threads=4,
        extra_docker_args=(),
        cleanup_tmp=True,
        engine="parabricks",
    )
    paths = runner._resolve_paths(sample_dir, "S4", ref)
    fq1 = sample_dir / "S4_1.fastq.gz"
    fq2 = sample_dir / "S4_2.fastq.gz"
    fq1.write_bytes(b"1")
    fq2.write_bytes(b"2")
    with patch.object(runner, "_docker_bin", return_value="/usr/bin/docker"):
        cmd = runner._build_docker_command(cfg, paths, [fq1, fq2])
    assert f"{paths.tmp_dir.resolve()}:{runner._CONTAINER_PB_TMP}" in cmd
    assert f"--tmp-dir={runner._CONTAINER_PB_TMP}" in cmd
    assert "--tmp-dir=/outputdir/tmp" not in cmd
    assert not any(arg.startswith("--tmp-dir=/outputdir/") for arg in cmd)


def test_host_fq2bam_tmp_dir_is_local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local = tmp_path / "scratch"
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(local))
    monkeypatch.setenv("METHYL_PARABRICKS_MODE", "host")
    monkeypatch.delenv("METHYL_PBRUN_BIN", raising=False)
    monkeypatch.setattr(runner.shutil, "which", lambda name: "/usr/bin/pbrun" if name == "pbrun" else None)
    sample_dir = tmp_path / "S4"
    sample_dir.mkdir()
    ref = tmp_path / "ref.fa"
    ref.write_text(">1\nAC\n", encoding="utf-8")
    cfg = runner.ParabricksConfig(
        image="host-pbrun",
        gpu_flags=(),
        bwa_threads=4,
        extra_docker_args=(),
        cleanup_tmp=True,
        engine="parabricks",
    )
    paths = runner._resolve_paths(sample_dir, "S4", ref)
    fq1 = sample_dir / "S4_1.fastq.gz"
    fq2 = sample_dir / "S4_2.fastq.gz"
    fq1.write_bytes(b"1")
    fq2.write_bytes(b"2")
    cmd = runner._build_host_fq2bam_meth_command(cfg, paths, [fq1, fq2])
    assert f"--tmp-dir={paths.tmp_dir.resolve()}" in cmd
    assert sample_dir.resolve() not in paths.tmp_dir.resolve().parents


def test_cleanup_tmp_removes_local_scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local = tmp_path / "scratch"
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(local))
    sample_dir = tmp_path / "S4"
    sample_dir.mkdir()
    decoy = sample_dir / "tmp"
    decoy.mkdir()
    (decoy / "keep").write_text("on-work", encoding="utf-8")
    ref = tmp_path / "ref.fa"
    ref.write_text(">1\nA\n", encoding="utf-8")
    paths = runner._resolve_paths(sample_dir, "S4", ref)
    runner._reset_tmp(paths)
    (paths.tmp_dir / "chunk").write_text("scratch", encoding="utf-8")
    runner._cleanup_tmp(paths)
    assert not paths.tmp_dir.exists()
    assert (decoy / "keep").read_text(encoding="utf-8") == "on-work"


def test_pbrun_timeout_default_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("METHYL_PBRUN_TIMEOUT_SEC", raising=False)
    assert runner._pbrun_timeout_seconds() == float(runner._DEFAULT_PBRUN_TIMEOUT_SEC)
    assert runner._DEFAULT_PBRUN_TIMEOUT_SEC >= 24 * 60 * 60
    monkeypatch.setenv("METHYL_PBRUN_TIMEOUT_SEC", "90")
    assert runner._pbrun_timeout_seconds() == 90.0
    monkeypatch.setenv("METHYL_PBRUN_TIMEOUT_SEC", "0")
    with pytest.raises(RuntimeError, match="METHYL_PBRUN_TIMEOUT_SEC"):
        runner._pbrun_timeout_seconds()


def test_run_fq2bam_meth_timeout_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local = tmp_path / "scratch"
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(local))
    monkeypatch.setenv("METHYL_PBRUN_TIMEOUT_SEC", "15")
    monkeypatch.setenv("METHYL_PARABRICKS_MODE", "host")
    monkeypatch.setenv("METHYL_PARABRICKS_IMAGE", "host-pbrun")
    monkeypatch.delenv("METHYL_PBRUN_BIN", raising=False)
    monkeypatch.setattr(runner.shutil, "which", lambda name: "/usr/bin/pbrun" if name == "pbrun" else None)
    sample_dir = tmp_path / "S9"
    sample_dir.mkdir()
    ref = tmp_path / "genome.fa"
    ref.write_text(">ref\n", encoding="utf-8")
    for path in runner.bwameth_c2t_index_paths(ref):
        path.write_bytes(b"")
    (sample_dir / "S9_1.fastq.gz").write_bytes(b"1")
    (sample_dir / "S9_2.fastq.gz").write_bytes(b"2")
    paths = runner._resolve_paths(sample_dir, "S9", ref)
    killed: dict[str, object] = {}

    class _HangProc:
        pid = 424242
        returncode = None
        stdout = None
        stderr = None

        def communicate(self, timeout=None):
            assert timeout == 15.0
            (paths.tmp_dir / "chunk").write_text("scratch", encoding="utf-8")
            raise subprocess.TimeoutExpired(["pbrun"], 15.0, stderr="pbutils.deleteTmpDir")

        def kill(self):
            killed["direct"] = True

        def wait(self, timeout=None):
            self.returncode = -signal.SIGKILL
            return self.returncode

    real_popen = subprocess.Popen

    def fake_popen(cmd, **kwargs):
        argv = list(cmd)
        if argv and str(argv[0]).endswith("pbrun"):
            assert kwargs.get("start_new_session") is True
            return _HangProc()
        return real_popen(argv, **kwargs)

    def fake_killpg(pid, sig):
        killed["pid"] = pid
        killed["sig"] = sig

    with patch("methyl_worker.capabilities._gpu_available", return_value=True):
        with patch("methyl_worker.parabricks_runner.subprocess.Popen", side_effect=fake_popen):
            with patch("methyl_worker.parabricks_runner.os.killpg", side_effect=fake_killpg):
                with pytest.raises(
                    RuntimeError,
                    match=r"timed out after 15s \(METHYL_PBRUN_TIMEOUT_SEC\) and was killed",
                ):
                    runner.run_fq2bam_meth(
                        sample_id="S9",
                        sample_dir=sample_dir,
                        reference_fasta=ref,
                        input_json={"resolvedConfig": {"engine": "parabricks"}},
                    )
    log_text = (sample_dir / "S9.fq2bam_meth.log").read_text(encoding="utf-8")
    assert "pbutils.deleteTmpDir" in log_text
    assert "timed out after 15s" in log_text
    assert killed["pid"] == 424242
    assert killed["sig"] == signal.SIGKILL
    assert not paths.tmp_dir.exists()


def test_run_fq2bam_meth_timeout_removes_docker_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = tmp_path / "scratch"
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(local))
    monkeypatch.setenv("METHYL_PBRUN_TIMEOUT_SEC", "15")
    monkeypatch.setenv("METHYL_PARABRICKS_MODE", "docker")
    monkeypatch.setenv("METHYL_PARABRICKS_IMAGE", "nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1")
    monkeypatch.setattr(runner, "_docker_bin", lambda: "/usr/bin/docker")
    sample_dir = tmp_path / "S10"
    sample_dir.mkdir()
    ref = tmp_path / "genome.fa"
    ref.write_text(">ref\n", encoding="utf-8")
    for path in runner.bwameth_c2t_index_paths(ref):
        path.write_bytes(b"")
    (sample_dir / "S10_1.fastq.gz").write_bytes(b"1")
    (sample_dir / "S10_2.fastq.gz").write_bytes(b"2")
    paths = runner._resolve_paths(sample_dir, "S10", ref)
    container_name = runner._docker_container_name(paths)
    killed: dict[str, object] = {}
    rm_cmds: list[list[str]] = []

    class _HangProc:
        pid = 515151
        returncode = None
        stdout = None
        stderr = None

        def communicate(self, timeout=None):
            (paths.tmp_dir / "chunk").write_text("scratch", encoding="utf-8")
            raise subprocess.TimeoutExpired(["docker"], 15.0, stderr="pbutils.deleteTmpDir")

        def kill(self):
            killed["direct"] = True

        def wait(self, timeout=None):
            self.returncode = -signal.SIGKILL
            return self.returncode

    real_popen = subprocess.Popen
    real_run = subprocess.run

    def fake_popen(cmd, **kwargs):
        argv = list(cmd)
        if "--name" in argv and container_name in argv:
            assert kwargs.get("start_new_session") is True
            return _HangProc()
        return real_popen(argv, **kwargs)

    def fake_killpg(pid, sig):
        killed["pid"] = pid
        killed["sig"] = sig

    def fake_run(cmd, **kwargs):
        argv = list(cmd)
        if len(argv) >= 2 and argv[1] == "rm":
            rm_cmds.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        return real_run(argv, **kwargs)

    with patch("methyl_worker.capabilities._gpu_available", return_value=True):
        with patch("methyl_worker.parabricks_runner.subprocess.Popen", side_effect=fake_popen):
            with patch("methyl_worker.parabricks_runner.os.killpg", side_effect=fake_killpg):
                with patch("methyl_worker.parabricks_runner.subprocess.run", side_effect=fake_run):
                    with pytest.raises(RuntimeError, match=r"timed out after 15s"):
                        runner.run_fq2bam_meth(
                            sample_id="S10",
                            sample_dir=sample_dir,
                            reference_fasta=ref,
                        )
    assert killed["pid"] == 515151
    assert killed["sig"] == signal.SIGKILL
    assert rm_cmds == [
        ["/usr/bin/docker", "rm", "-f", container_name],
        ["/usr/bin/docker", "rm", "-f", container_name],
    ]
    assert not paths.tmp_dir.exists()


def test_align_subprocess_drops_leftover_container_before_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stable --name from a crashed run is removed before the next docker run."""
    monkeypatch.setenv("METHYL_PBRUN_TIMEOUT_SEC", "30")
    log_path = tmp_path / "align.log"
    order: list[str] = []
    killed: list[int] = []

    class _OkProc:
        pid = 101
        returncode = 0
        stdout = None
        stderr = None

        def communicate(self, timeout=None):
            order.append("communicate")
            return "aligned", ""

        def kill(self) -> None:
            killed.append(self.pid)

        def wait(self, timeout=None):
            return 0

    cmd = ["/usr/bin/docker", "run", "--rm", "--name", "methyl-pb-retry", "image", "pbrun"]

    def fake_popen(argv, **kwargs):
        order.append("popen")
        assert kwargs.get("start_new_session") is True
        return _OkProc()

    def fake_run(argv, **kwargs):
        order.append("rm")
        assert list(argv) == ["/usr/bin/docker", "rm", "-f", "methyl-pb-retry"]
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    def fake_killpg(pid, sig):
        killed.append(pid)

    with patch("methyl_worker.parabricks_runner.subprocess.Popen", side_effect=fake_popen):
        with patch("methyl_worker.parabricks_runner.subprocess.run", side_effect=fake_run):
            with patch("methyl_worker.parabricks_runner.os.killpg", side_effect=fake_killpg):
                completed = runner._run_align_subprocess(cmd, log_path=log_path, label="align")
    assert order == ["rm", "popen", "communicate"]
    assert completed.returncode == 0
    assert completed.stdout == "aligned"
    assert killed == []


def test_align_subprocess_tears_down_before_work_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill the session and container before any /work log append on failure."""
    monkeypatch.setenv("METHYL_PBRUN_TIMEOUT_SEC", "15")
    log_path = tmp_path / "align.log"
    events: list[str] = []

    class _HangProc:
        pid = 4242
        returncode = None
        stdout = None
        stderr = None

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(["docker"], 15.0, stderr="hung")

        def kill(self) -> None:
            events.append("kill")

        def wait(self, timeout=None):
            events.append("wait")
            self.returncode = -signal.SIGKILL
            return self.returncode

    cmd = ["/usr/bin/docker", "run", "--rm", "--name", "methyl-pb-order", "image", "pbrun"]

    def fake_popen(argv, **kwargs):
        return _HangProc()

    def fake_killpg(pid, sig):
        events.append("killpg")

    def fake_run(argv, **kwargs):
        events.append("docker-rm")
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    def fake_append(path, text):
        events.append("log")
        path.write_text(text, encoding="utf-8")

    with patch("methyl_worker.parabricks_runner.subprocess.Popen", side_effect=fake_popen):
        with patch("methyl_worker.parabricks_runner.os.killpg", side_effect=fake_killpg):
            with patch("methyl_worker.parabricks_runner.subprocess.run", side_effect=fake_run):
                with patch("methyl_worker.parabricks_runner._append_log", side_effect=fake_append):
                    with pytest.raises(RuntimeError, match="timed out after 15s"):
                        runner._run_align_subprocess(cmd, log_path=log_path, label="align")
    kill_at = events.index("killpg")
    log_at = events.index("log")
    assert kill_at < log_at
    assert "docker-rm" in events[kill_at:log_at]

    events.clear()

    class _BoomProc(_HangProc):
        def communicate(self, timeout=None):
            raise OSError("broken pipe")

    def fake_boom(argv, **kwargs):
        return _BoomProc()

    with patch("methyl_worker.parabricks_runner.subprocess.Popen", side_effect=fake_boom):
        with patch("methyl_worker.parabricks_runner.os.killpg", side_effect=fake_killpg):
            with patch("methyl_worker.parabricks_runner.subprocess.run", side_effect=fake_run):
                with patch("methyl_worker.parabricks_runner._append_log", side_effect=fake_append):
                    with pytest.raises(OSError, match="broken pipe"):
                        runner._run_align_subprocess(cmd, log_path=log_path, label="align")
    kill_at = events.index("killpg")
    log_at = events.index("log")
    assert kill_at < log_at
    assert "docker-rm" in events[kill_at:log_at]


def test_align_subprocess_tears_down_when_communicate_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-timeout communicate error still kills the session and the GPU container."""
    monkeypatch.setenv("METHYL_PBRUN_TIMEOUT_SEC", "30")
    log_path = tmp_path / "align.log"
    killed: dict[str, object] = {}
    rm_cmds: list[list[str]] = []

    class _BoomProc:
        pid = 303
        returncode = None
        stdout = None
        stderr = None

        def communicate(self, timeout=None):
            raise OSError("broken pipe")

        def kill(self) -> None:
            killed["direct"] = True

        def wait(self, timeout=None):
            self.returncode = -signal.SIGKILL
            return self.returncode

    cmd = ["/usr/bin/docker", "run", "--rm", "--name", "methyl-pb-boom", "image", "pbrun"]

    def fake_popen(argv, **kwargs):
        assert kwargs.get("start_new_session") is True
        return _BoomProc()

    def fake_killpg(pid, sig):
        killed["pid"] = pid
        killed["sig"] = sig

    def fake_run(argv, **kwargs):
        rm_cmds.append(list(argv))
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    with patch("methyl_worker.parabricks_runner.subprocess.Popen", side_effect=fake_popen):
        with patch("methyl_worker.parabricks_runner.os.killpg", side_effect=fake_killpg):
            with patch("methyl_worker.parabricks_runner.subprocess.run", side_effect=fake_run):
                with pytest.raises(OSError, match="broken pipe"):
                    runner._run_align_subprocess(cmd, log_path=log_path, label="align")
    assert killed["pid"] == 303
    assert killed["sig"] == signal.SIGKILL
    assert rm_cmds == [
        ["/usr/bin/docker", "rm", "-f", "methyl-pb-boom"],
        ["/usr/bin/docker", "rm", "-f", "methyl-pb-boom"],
    ]
    log_text = log_path.read_text(encoding="utf-8")
    assert "failed before exit (OSError: broken pipe)" in log_text


def test_run_fq2bam_meth_communicate_error_kills_and_cleans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scratch is removed only after the host align session is killed."""
    local = tmp_path / "scratch"
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(local))
    monkeypatch.setenv("METHYL_PBRUN_TIMEOUT_SEC", "30")
    monkeypatch.setenv("METHYL_PARABRICKS_MODE", "host")
    monkeypatch.setenv("METHYL_PARABRICKS_IMAGE", "host-pbrun")
    monkeypatch.delenv("METHYL_PBRUN_BIN", raising=False)
    monkeypatch.setattr(runner.shutil, "which", lambda name: "/usr/bin/pbrun" if name == "pbrun" else None)
    sample_dir = tmp_path / "S11"
    sample_dir.mkdir()
    ref = tmp_path / "genome.fa"
    ref.write_text(">ref\n", encoding="utf-8")
    for path in runner.bwameth_c2t_index_paths(ref):
        path.write_bytes(b"")
    (sample_dir / "S11_1.fastq.gz").write_bytes(b"1")
    (sample_dir / "S11_2.fastq.gz").write_bytes(b"2")
    paths = runner._resolve_paths(sample_dir, "S11", ref)
    killed: dict[str, object] = {}

    class _BoomProc:
        pid = 616161
        returncode = None
        stdout = None
        stderr = None

        def communicate(self, timeout=None):
            (paths.tmp_dir / "chunk").write_text("scratch", encoding="utf-8")
            raise OSError("broken pipe")

        def kill(self) -> None:
            killed["direct"] = True

        def wait(self, timeout=None):
            self.returncode = -signal.SIGKILL
            return self.returncode

    def fake_popen(cmd, **kwargs):
        argv = list(cmd)
        if argv and str(argv[0]).endswith("pbrun"):
            assert kwargs.get("start_new_session") is True
            return _BoomProc()
        raise AssertionError(argv)

    def fake_killpg(pid, sig):
        killed["pid"] = pid
        killed["sig"] = sig

    with patch("methyl_worker.capabilities._gpu_available", return_value=True):
        with patch("methyl_worker.parabricks_runner.subprocess.Popen", side_effect=fake_popen):
            with patch("methyl_worker.parabricks_runner.os.killpg", side_effect=fake_killpg):
                with pytest.raises(OSError, match="broken pipe"):
                    runner.run_fq2bam_meth(
                        sample_id="S11",
                        sample_dir=sample_dir,
                        reference_fasta=ref,
                        input_json={"resolvedConfig": {"engine": "parabricks"}},
                    )
    assert killed["pid"] == 616161
    assert killed["sig"] == signal.SIGKILL
    assert not paths.tmp_dir.exists()
    log_text = (sample_dir / "S11.fq2bam_meth.log").read_text(encoding="utf-8")
    assert "failed before exit (OSError: broken pipe)" in log_text


def test_align_subprocess_timeout_kills_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("METHYL_PBRUN_TIMEOUT_SEC", "1")
    log_path = tmp_path / "align.log"
    pid_path = tmp_path / "child.pid"
    quoted_pid = shlex.quote(str(pid_path))
    cmd = ["bash", "-c", f"sleep 30 & echo $! > {quoted_pid}; wait"]
    child_pid: int | None = None
    try:
        with pytest.raises(RuntimeError, match=r"timed out after 1s"):
            runner._run_align_subprocess(cmd, log_path=log_path, label="pbrun")
        child_pid = int(pid_path.read_text(encoding="utf-8").strip())
        deadline = time.time() + 2
        alive = True
        while time.time() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        assert not alive
    finally:
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
