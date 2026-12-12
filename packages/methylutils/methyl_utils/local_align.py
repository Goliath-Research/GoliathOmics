"""Worker-local alignment products (BAM / .bai) for SamplePrep.

The aligned BAM never lives on the shared ``/work`` mount. Align writes it
under the worker's local scratch root and every BAM consumer (alignment QC,
fragmentomics, MethylExtractor, ``sample.delete_bam``) runs on the same worker
because those actions are catalog-pinned with ``require_previous_worker``.

Scratch root: ``METHYL_LOCAL_TMP``, else ``$TMPDIR/methyl-pb``, else
``/tmp/methyl-pb``. Per-sample products go to ``<root>/bam/<slug>-<digest>/``
where ``digest`` hashes the resolved ``sampleDir`` so separate arms of one
sample do not collide.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from pathlib import Path
from typing import Optional

from methyl_domain.coded_ids import validate_sample_code

DEFAULT_LOCAL_TMP_ROOT = Path("/tmp/methyl-pb")
NON_EXPORTABLE_ALIGNMENT_SUFFIXES: frozenset[str] = frozenset(
    {".bam", ".bai", ".cram", ".crai", ".sam"}
)


def is_non_exportable_alignment_path(path: Path | str) -> bool:
    """True when ``path`` is a BAM/BAI/CRAM/CRAI/SAM alignment file that must never leave worker scratch."""
    name = Path(path).name.lower()
    return any(name.endswith(suffix) for suffix in NON_EXPORTABLE_ALIGNMENT_SUFFIXES)


def _shared_work_mount() -> Path:
    raw = (
        os.environ.get("GOLIATH_WORK_MOUNT", "").strip()
        or os.environ.get("GOLIATH_WORK_ROOT", "").strip()
        or "/work"
    )
    return Path(raw).expanduser()


def _assert_not_on_work_mount(candidate: Path) -> Path:
    work_mount = _shared_work_mount()
    work_real = work_mount.resolve()
    cand_real = candidate.resolve()
    if cand_real == work_real or cand_real.is_relative_to(work_real):
        raise ValueError(
            f"Local scratch root {candidate} resolves onto shared work mount {work_mount}; "
            "BAMs and local scratch must stay on worker-local disk"
        )
    return candidate


def local_tmp_root() -> Path:
    """Worker-local scratch root (never the shared work mount)."""
    explicit = os.environ.get("METHYL_LOCAL_TMP", "").strip()
    if explicit:
        return _assert_not_on_work_mount(Path(explicit).expanduser())
    tmpdir = os.environ.get("TMPDIR", "").strip()
    if tmpdir:
        return _assert_not_on_work_mount(Path(tmpdir).expanduser() / "methyl-pb")
    return _assert_not_on_work_mount(DEFAULT_LOCAL_TMP_ROOT)


def sweep_boot_local_align(root: Optional[Path] = None) -> int:
    """Delete all leftover worker-local BAM/extract dirs on worker boot regardless of age.

    When a worker crashes or restarts, any pinned task cannot resume on the old
    scratch state and restarts from Align; sweeping on boot ensures no orphaned
    BAMs remain on local disk.
    """
    base = _assert_not_on_work_mount(root) if root is not None else local_tmp_root()
    removed = 0
    for sub in ("bam", "extract"):
        sub_dir = base / sub
        if not sub_dir.is_dir():
            continue
        for child in list(sub_dir.iterdir()):
            if child.is_dir():
                removed += sum(1 for p in child.rglob("*") if p.is_file())
                shutil.rmtree(child, ignore_errors=True)
            elif child.is_file():
                child.unlink(missing_ok=True)
                removed += 1
    return removed


def sample_scratch_name(sample_id: str, sample_dir: Path | str) -> str:
    """Stable ``<code-slug>-<digest>`` name for one sample arm (O5/O6 coded IDs only)."""
    validated_code = validate_sample_code(sample_id)
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", validated_code).strip("._") or "sample"
    digest = hashlib.sha256(str(Path(sample_dir).resolve()).encode()).hexdigest()[:10]
    return f"{slug}-{digest}"


def local_align_dir(sample_id: str, sample_dir: Path | str) -> Path:
    """Directory that holds this arm's BAM and index on the worker."""
    return local_tmp_root() / "bam" / sample_scratch_name(sample_id, sample_dir)


def local_extract_dir(sample_id: str, sample_dir: Path | str) -> Path:
    """Worker-local MethylExtractor output directory for one sample arm."""
    return local_tmp_root() / "extract" / sample_scratch_name(sample_id, sample_dir)


def local_bam_path(sample_id: str, sample_dir: Path | str) -> Path:
    return local_align_dir(sample_id, sample_dir) / f"{sample_id}.bam"


def find_local_bam(sample_id: str, sample_dir: Path | str) -> Optional[Path]:
    """Return the worker-local BAM when present and non-empty."""
    path = local_bam_path(sample_id, sample_dir)
    if path.is_file() and path.stat().st_size > 0:
        return path
    return None


def remove_local_align(sample_id: str, sample_dir: Path | str) -> int:
    """Delete the worker-local BAM, index and align directory. Returns files removed."""
    root = local_align_dir(sample_id, sample_dir)
    if not root.exists():
        return 0
    removed = sum(1 for p in root.rglob("*") if p.is_file())
    shutil.rmtree(root, ignore_errors=True)
    return removed
