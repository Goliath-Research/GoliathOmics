"""Worker-side MIT GoliathAlign MojoLongReadAlign runner (NVIDIA CUDA / AMD HIP / CPU)."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from methyl_utils.local_align import local_align_dir, local_bam_path
from methyl_utils.sample_arm_layout import sample_root_from_sample_dir
from methyl_worker.mojo_align_env import image_pin

logger = logging.getLogger(__name__)

GOLIATH_ALIGN_BIN_ENV = "GOLIATH_ALIGN_BIN"
DEFAULT_GOLIATH_ALIGN_BIN = "methylGrapher"


def _resolve_goliath_align_command(_step_cfg: Mapping[str, Any] | None = None) -> tuple[str, List[str]]:
    """Return ('bin' | 'docker' | 'python', base_cmd) from operator env or PATH."""
    explicit_bin = str(
        os.environ.get(GOLIATH_ALIGN_BIN_ENV, "")
        or os.environ.get("METHYL_METHYLGRAPHER_BIN", "")
    ).strip()
    if explicit_bin:
        found = shutil.which(explicit_bin) or explicit_bin
        if Path(found).is_file() or shutil.which(explicit_bin):
            if found.endswith(".py"):
                return "python", [sys.executable, found]
            return "bin", [found]

    path_bin = shutil.which(DEFAULT_GOLIATH_ALIGN_BIN)
    if path_bin:
        return "bin", [path_bin]

    img = str(image_pin()).strip()
    if img and shutil.which("docker"):
        return "docker", ["docker", "run", "--rm", img]

    raise RuntimeError(
        "GoliathAlign (methylGrapher MojoLongReadAlign) is not configured on PATH "
        "(set GOLIATH_ALIGN_BIN or GOLIATH_ALIGN_IMAGE)."
    )


def _find_input_reads(
    sample_id: str, sample_dir: Path, sample_root: Optional[Path]
) -> tuple[str, Path]:
    """Return ('bam' | 'fq', path) for long-read alignment input."""
    local_dir = local_align_dir(sample_id, sample_dir)
    out_bam = local_bam_path(sample_id, sample_dir)
    if local_dir.is_dir():
        ubam_local = local_dir / f"{sample_id}.ubam.bam"
        if ubam_local.is_file() and ubam_local.stat().st_size > 0:
            return "bam", ubam_local
        local_bams = sorted(
            p
            for p in local_dir.rglob("*.bam")
            if p.is_file()
            and p.stat().st_size > 0
            and not p.name.endswith(".aligned.bam")
            and p.resolve() != out_bam.resolve()
        )
        if local_bams:
            return "bam", local_bams[0]

    for base in (sample_root, sample_dir):
        if base is None or not base.is_dir():
            continue
        preferred = base / f"{sample_id}.ubam.bam"
        if preferred.is_file() and preferred.stat().st_size > 0:
            return "bam", preferred
        bams = sorted(
            p for p in base.rglob("*.bam") if p.is_file() and not p.name.endswith(".aligned.bam")
        )
        if bams:
            return "bam", bams[0]

    for base in (sample_root, sample_dir):
        if base is None or not base.is_dir():
            continue
        for pat in ("*.fastq.gz", "*.fq.gz", "*.fastq", "*.fq"):
            matches = sorted(p for p in base.rglob(pat) if p.is_file())
            if matches:
                return "fq", matches[0]

    raise RuntimeError(
        f"No Nanopore uBAM/BAM/FASTQ found for {sample_id} under {sample_root} or {sample_dir}"
    )


def run_goliath_longread_align(
    *,
    sample_id: str,
    sample_dir: str | Path,
    reference_fasta: str | Path,
    input_json: Mapping[str, Any],
) -> Dict[str, Any]:
    """Run GoliathAlign MojoLongReadAlign and emit worker-local coordinate-sorted BAM."""
    sample_path = Path(sample_dir).expanduser().resolve()
    sample_path.mkdir(parents=True, exist_ok=True)
    ref_path = Path(reference_fasta).expanduser().resolve()
    if not ref_path.is_file():
        raise RuntimeError(f"reference FASTA not found: {ref_path}")

    raw_root = input_json.get("sampleRoot")
    sample_root = (
        Path(str(raw_root)).expanduser().resolve()
        if raw_root
        else sample_root_from_sample_dir(sample_path, sample_id)
    )

    from methyl_utils.action_config_resolver import resolve_from_task_input

    step_cfg = resolve_from_task_input("goliath_longread_align", input_json)
    mode, base_cmd = _resolve_goliath_align_command(step_cfg)
    input_kind, reads_path = _find_input_reads(sample_id, sample_path, sample_root)

    out_bam = local_bam_path(sample_id, sample_path)
    out_bam.parent.mkdir(parents=True, exist_ok=True)
    out_bai = Path(f"{out_bam}.bai")

    device = str(step_cfg.get("device") or "auto").strip().lower()
    if device not in {"auto", "nvidia", "amd", "cpu"}:
        device = "auto"
    mapper = str(step_cfg.get("mapper") or "auto").strip().lower()
    if mapper not in {"auto", "mojo", "minimap2"}:
        mapper = "auto"
    threads = int(step_cfg.get("threads") or 4)
    k = int(step_cfg.get("k") or 15)
    w = int(step_cfg.get("w") or 10)

    args = [
        "MojoLongReadAlign",
        "-in_bam" if input_kind == "bam" else "-fq",
        str(reads_path),
        "-ref",
        str(ref_path),
        "-out_bam",
        str(out_bam),
        "-out_qc_dir",
        str(sample_path),
        "-sample_id",
        sample_id,
        "-device",
        device,
        "-t",
        str(threads),
        "-k",
        str(k),
        "-w",
        str(w),
        "-mapper",
        mapper,
    ]
    if mode == "docker":
        img = str(image_pin()).strip()
        cmd: Sequence[str] = [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{reads_path.parent}:/in_reads:ro",
            "-v",
            f"{ref_path.parent}:/ref:ro",
            "-v",
            f"{out_bam.parent}:/out_bam",
            "-v",
            f"{sample_path}:/out_qc",
            img,
            "MojoLongReadAlign",
            "-in_bam" if input_kind == "bam" else "-fq",
            f"/in_reads/{reads_path.name}",
            "-ref",
            f"/ref/{ref_path.name}",
            "-out_bam",
            f"/out_bam/{out_bam.name}",
            "-out_qc_dir",
            "/out_qc",
            "-sample_id",
            sample_id,
            "-device",
            device,
            "-t",
            str(threads),
            "-k",
            str(k),
            "-w",
            str(w),
            "-mapper",
            mapper,
        ]
    else:
        cmd = [*base_cmd, *args]

    proc = subprocess.run(list(cmd), capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-600:]
        raise RuntimeError(f"MojoLongReadAlign failed (rc={proc.returncode}): {tail}")
    if not out_bam.is_file() or out_bam.stat().st_size == 0:
        raise RuntimeError(f"MojoLongReadAlign did not produce BAM: {out_bam}")

    metrics_path = sample_path / f"{sample_id}.alignment_metrics.json"
    metrics: Dict[str, Any] = {}
    if metrics_path.is_file():
        try:
            loaded = json.loads(metrics_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                metrics = loaded
        except (OSError, json.JSONDecodeError):
            metrics = {}
    metrics.setdefault("sample_id", sample_id)
    metrics.setdefault("tool", "MojoLongReadAlign")
    metrics["alignment_mode"] = "nanopore_linear"
    metrics.setdefault("mod_tags_preserved", True)
    metrics_path.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")

    return {
        "sampleId": sample_id,
        "bamPath": str(out_bam),
        "baiPath": str(out_bai) if out_bai.is_file() else None,
        "metricsJson": str(metrics_path),
        "device": device,
        "mapper": mapper,
        "modTagsPreserved": bool(metrics.get("mod_tags_preserved", True)),
        "n_reads_total": metrics.get("n_reads_total"),
        "n_reads_mapped": metrics.get("n_reads_mapped"),
    }
