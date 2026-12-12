"""Tests for O6 — BAM locality enforcement in Python, boot crash cleanup, and archive refusal."""

from __future__ import annotations

from pathlib import Path

import pytest

from methyl_domain.sample_storage import FileSampleDestination
from methyl_utils import local_align
from methyl_worker.sample_archive import (
    UploadTarget,
    _CloudClients,
    _upload_one,
    archive_sample,
    upload_h5_files,
)


def test_local_tmp_root_refuses_shared_work_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("GOLIATH_WORK_MOUNT", str(work))

    # Direct /work root
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(work))
    with pytest.raises(ValueError, match="shared work mount"):
        local_align.local_tmp_root()

    # Subdirectory under /work
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(work / "scratch"))
    with pytest.raises(ValueError, match="shared work mount"):
        local_align.local_tmp_root()

    # Symlink pointing onto /work
    inside = work / "inside"
    inside.mkdir()
    link = tmp_path / "link-scratch"
    link.symlink_to(inside)
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(link))
    with pytest.raises(ValueError, match="shared work mount"):
        local_align.local_tmp_root()

    # TMPDIR pointing under /work
    monkeypatch.delenv("METHYL_LOCAL_TMP")
    monkeypatch.setenv("TMPDIR", str(work / "tmp"))
    with pytest.raises(ValueError, match="shared work mount"):
        local_align.local_tmp_root()


def test_sweep_boot_local_align_removes_fresh_bams_after_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    scratch = tmp_path / "local-scratch"
    monkeypatch.setenv("GOLIATH_WORK_MOUNT", str(work))
    monkeypatch.setenv("METHYL_LOCAL_TMP", str(scratch))

    arm = work / "samples" / "S1" / "align.linear.parabricks"
    arm.mkdir(parents=True)
    bam = local_align.local_bam_path("S1", arm)
    bam.parent.mkdir(parents=True, exist_ok=True)
    bam.write_bytes(b"BAMDATA")
    (bam.parent / "S1.bam.bai").write_bytes(b"BAIDATA")
    ext_dir = local_align.local_extract_dir("S1", arm)
    ext_dir.mkdir(parents=True, exist_ok=True)
    (ext_dir / "1-CG.h5").write_bytes(b"H5")
    # Unrelated sibling directory outside bam/extract must be untouched
    keep = scratch / "keep"
    keep.mkdir()
    (keep / "marker.txt").write_text("ok", encoding="utf-8")

    removed = local_align.sweep_boot_local_align()
    assert removed == 3
    assert not bam.parent.exists()
    assert not ext_dir.exists()
    assert (keep / "marker.txt").is_file()


@pytest.mark.parametrize("filename", ["S1.bam", "S1.bam.bai", "S1.cram", "S1.cram.crai", "S1.sam"])
def test_archive_sample_refuses_directory_containing_alignment_file(
    tmp_path: Path, filename: str
) -> None:
    sample_dir = tmp_path / "samples" / "S1"
    sample_dir.mkdir(parents=True)
    (sample_dir / "S1.json").write_text("{}", encoding="utf-8")
    (sample_dir / filename).write_bytes(b"ALIGNMENT")

    dest_root = tmp_path / "archive-dest"
    dest = FileSampleDestination(basePath=str(dest_root))

    with pytest.raises(ValueError, match="non-exportable alignment file"):
        archive_sample(
            sample_dir=str(sample_dir),
            sample_id="S1",
            sample_destination=dest,
            mode="full",
        )
    assert not dest_root.exists()


def test_upload_h5_files_refuses_bam_file(tmp_path: Path) -> None:
    sample_dir = tmp_path / "samples" / "S1"
    sample_dir.mkdir(parents=True)
    (sample_dir / "S1.bam").write_bytes(b"BAM")

    dest_root = tmp_path / "dest"
    dest = FileSampleDestination(basePath=str(dest_root))
    with pytest.raises(ValueError, match="non-exportable alignment file"):
        upload_h5_files(
            sample_dir=str(sample_dir),
            h5_destination=dest,
            h5_files=["S1.bam"],
        )


def test_upload_one_refuses_bam_by_local_or_relative_name(tmp_path: Path) -> None:
    src = tmp_path / "S1.bam"
    src.write_bytes(b"BAM")
    dest_root = tmp_path / "dest"
    target = UploadTarget(scheme="file", local_root=dest_root)
    with pytest.raises(ValueError, match="non-exportable alignment file"):
        _upload_one(src, "qc/S1.bin", target, _CloudClients())

    benign = tmp_path / "S1.bin"
    benign.write_bytes(b"DATA")
    with pytest.raises(ValueError, match="non-exportable alignment file"):
        _upload_one(benign, "align/S1.bam", target, _CloudClients())
