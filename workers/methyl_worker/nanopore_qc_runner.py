"""Nanopore linear BAM validation and single-end long-read alignment QC.

Evaluates MetricsFamily.NANOPORE_LINEAR directly from coordinate-sorted linear
modBAMs without enforcing Illumina paired-end (properly_paired) or bisulfite
conversion guardrails.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import statistics
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from methyl_alignment_qc.core.metrics_family import MetricsFamily
from methyl_utils.local_align import find_local_bam, local_align_dir, local_bam_path
from methyl_utils.sample_arm_layout import sample_root_from_sample_dir

logger = logging.getLogger(__name__)

_MM_TOKEN_RE = re.compile(r"[ACGTN][+-]([A-Za-z]|[0-9]+)[.?]?")


def _extract_mm_codes(mm_value: str) -> List[str]:
    codes: List[str] = []
    for chunk in str(mm_value).split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        m = _MM_TOKEN_RE.match(chunk)
        if m:
            codes.append(m.group(1))
    return codes


def _find_sample_bam(
    sample_id: str,
    sample_dir: Path,
    sample_root: Optional[Path] = None,
) -> Path:
    local_bam = find_local_bam(sample_id, sample_dir)
    if local_bam is not None:
        return local_bam

    local_dir = local_align_dir(sample_id, sample_dir)
    for base in (local_dir, sample_dir, sample_root):
        if base is None or not base.is_dir():
            continue
        direct = base / f"{sample_id}.bam"
        if direct.is_file() and direct.stat().st_size > 0:
            return direct
        bams = sorted(p for p in base.rglob("*.bam") if p.is_file() and p.stat().st_size > 0)
        if bams:
            return bams[0]

    raise RuntimeError(f"No aligned BAM found for {sample_id} in local scratch or {sample_dir}")


def _ensure_indexed(bam_path: Path) -> Path:
    bai_path = Path(f"{bam_path}.bai")
    if bai_path.is_file() and bai_path.stat().st_size > 0:
        return bai_path
    alt_bai = bam_path.with_suffix(".bai")
    if alt_bai.is_file() and alt_bai.stat().st_size > 0:
        return alt_bai
    try:
        import pysam  # type: ignore

        pysam.index(str(bam_path))
        if bai_path.is_file():
            return bai_path
    except Exception:
        pass
    samtools = shutil.which("samtools")
    if samtools:
        proc = subprocess.run([samtools, "index", str(bam_path)], capture_output=True, text=True, check=False)
        if proc.returncode == 0 and bai_path.is_file():
            return bai_path
    raise RuntimeError(f"Failed to index BAM {bam_path}: install pysam or samtools")


def _compute_n50(lengths: List[int]) -> int:
    if not lengths:
        return 0
    ordered = sorted(lengths, reverse=True)
    half = sum(ordered) / 2.0
    running = 0
    for val in ordered:
        running += val
        if running >= half:
            return int(val)
    return int(ordered[-1])


def _scan_bam_with_pysam(
    bam_path: Path, *, max_mod_scan: int = 2000
) -> Tuple[bool, int, int, int, int, int, List[int], List[float], Set[str]]:
    import pysam  # type: ignore

    total_reads = 0
    mapped_reads = 0
    supplementary_reads = 0
    mapped_bases = 0
    lengths: List[int] = []
    qscores: List[float] = []
    mod_codes: Set[str] = set()
    ref_len = 0

    with pysam.AlignmentFile(str(bam_path), "rb", check_sq=False) as bam:
        header = bam.header.to_dict()
        so = (header.get("HD") or {}).get("SO") == "coordinate"
        for sq in header.get("SQ") or []:
            ref_len += int(sq.get("LN") or 0)
        for idx, read in enumerate(bam.fetch(until_eof=True)):
            if read.is_secondary:
                continue
            if read.is_supplementary:
                supplementary_reads += 1
                continue
            total_reads += 1
            if not read.is_unmapped:
                mapped_reads += 1
                qlen = int(read.query_length or len(read.query_sequence or ""))
                if qlen > 0:
                    lengths.append(qlen)
                    mapped_bases += qlen
                quals = read.query_qualities
                if quals:
                    qscores.append(float(sum(quals)) / len(quals))
            if idx < max_mod_scan:
                for tag in ("MM", "Mm"):
                    if read.has_tag(tag):
                        mod_codes.update(_extract_mm_codes(str(read.get_tag(tag))))
    return (
        so,
        ref_len,
        total_reads,
        mapped_reads,
        supplementary_reads,
        mapped_bases,
        lengths,
        qscores,
        mod_codes,
    )


def _scan_bam_with_samtools(
    bam_path: Path, *, max_mod_scan: int = 2000
) -> Tuple[bool, int, int, int, int, int, List[int], List[float], Set[str]]:
    samtools = shutil.which("samtools")
    if not samtools:
        raise RuntimeError("Neither pysam nor samtools is available to inspect BAM")

    hdr = subprocess.run([samtools, "view", "-H", str(bam_path)], capture_output=True, text=True, check=True)
    so = False
    ref_len = 0
    for line in hdr.stdout.splitlines():
        if line.startswith("@HD") and "SO:coordinate" in line:
            so = True
        elif line.startswith("@SQ"):
            for tok in line.split("\t"):
                if tok.startswith("LN:"):
                    ref_len += int(tok[3:])

    body = subprocess.run([samtools, "view", str(bam_path)], capture_output=True, text=True, check=True)
    total_reads = 0
    mapped_reads = 0
    supplementary_reads = 0
    mapped_bases = 0
    lengths: List[int] = []
    qscores: List[float] = []
    mod_codes: Set[str] = set()
    for idx, line in enumerate(body.stdout.splitlines()):
        if not line.strip():
            continue
        cols = line.split("\t")
        if len(cols) < 11:
            continue
        flag = int(cols[1])
        if flag & 256:
            continue
        if flag & 2048:
            supplementary_reads += 1
            continue
        total_reads += 1
        if (flag & 4) == 0:
            mapped_reads += 1
            seq = cols[9]
            if seq != "*":
                lengths.append(len(seq))
                mapped_bases += len(seq)
            qual = cols[10]
            if qual and qual != "*":
                qscores.append(sum(ord(ch) - 33 for ch in qual) / len(qual))
        if idx < max_mod_scan:
            for field in cols[11:]:
                if field.startswith(("MM:Z:", "Mm:Z:")):
                    mod_codes.update(_extract_mm_codes(field.split(":", 2)[2]))
    return (
        so,
        ref_len,
        total_reads,
        mapped_reads,
        supplementary_reads,
        mapped_bases,
        lengths,
        qscores,
        mod_codes,
    )


def _scan_bam(bam_path: Path) -> Tuple[bool, int, int, int, int, int, List[int], List[float], Set[str]]:
    try:
        return _scan_bam_with_pysam(bam_path)
    except ImportError:
        return _scan_bam_with_samtools(bam_path)


def run_validate_mod_bam(
    *,
    sample_id: str,
    sample_dir: str | Path,
    input_json: Mapping[str, Any],
) -> Dict[str, Any]:
    """Validate pre-aligned linear modBAM and stage/index it in local scratch."""
    sample_path = Path(sample_dir).expanduser().resolve()
    sample_path.mkdir(parents=True, exist_ok=True)
    raw_root = input_json.get("sampleRoot")
    sample_root = (
        Path(str(raw_root)).expanduser().resolve()
        if raw_root
        else sample_root_from_sample_dir(sample_path, sample_id)
    )

    from methyl_utils.action_config_resolver import resolve_from_task_input

    step_cfg = resolve_from_task_input("nanopore_qc", input_json)
    src_bam = _find_sample_bam(sample_id, sample_path, sample_root)
    dst_bam = local_bam_path(sample_id, sample_path)
    if src_bam.resolve() != dst_bam.resolve():
        dst_bam.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_bam, dst_bam)

    so, ref_len, total_reads, mapped_reads, _supp, _bases, _lens, _qs, mod_codes = _scan_bam(dst_bam)
    if not so:
        raise RuntimeError(f"Pre-aligned modBAM is not coordinate-sorted (missing SO:coordinate): {dst_bam}")
    if ref_len <= 0 or mapped_reads == 0:
        raise RuntimeError(f"Pre-aligned modBAM has no mapped reads or @SQ contigs: {dst_bam}")

    require_mod_tags = bool((step_cfg.get("guardrails") or {}).get("require_mod_tags", True))
    if require_mod_tags and not mod_codes:
        raise RuntimeError(f"Pre-aligned modBAM has no MM/ML modification tags: {dst_bam}")

    bai_path = _ensure_indexed(dst_bam)
    metrics_path = sample_path / f"{sample_id}.alignment_metrics.json"
    metrics = {
        "sample_id": sample_id,
        "tool": "sample.validate_mod_bam",
        "alignment_mode": "nanopore_linear",
        "coordinate_sorted": True,
        "indexed": True,
        "mod_tags_present": bool(mod_codes),
        "mod_codes_found": sorted(mod_codes),
        "n_reads_total": total_reads,
        "n_reads_mapped": mapped_reads,
        "exported_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    metrics_path.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    return {
        "sampleId": sample_id,
        "bamPath": str(dst_bam),
        "baiPath": str(bai_path),
        "metricsJson": str(metrics_path),
        "coordinateSorted": True,
        "indexed": True,
        "modTagsPresent": bool(mod_codes),
        "modCodesFound": sorted(mod_codes),
    }


def run_nanopore_align_qc(
    *,
    sample_id: str,
    sample_dir: str | Path,
    input_json: Mapping[str, Any],
) -> Dict[str, Any]:
    """Compute MetricsFamily.NANOPORE_LINEAR QC and evaluate long-read guardrails."""
    sample_path = Path(sample_dir).expanduser().resolve()
    if not sample_path.is_dir():
        raise RuntimeError(f"sampleDir not found: {sample_path}")
    raw_root = input_json.get("sampleRoot")
    sample_root = (
        Path(str(raw_root)).expanduser().resolve()
        if raw_root
        else sample_root_from_sample_dir(sample_path, sample_id)
    )

    from methyl_utils.action_config_resolver import resolve_from_task_input

    step_cfg = resolve_from_task_input("nanopore_qc", input_json)
    guard_cfg = dict(step_cfg.get("guardrails") or {})
    min_mapping_rate = float(guard_cfg.get("min_mapping_rate", 0.70))
    min_read_n50 = int(guard_cfg.get("min_read_n50", 500))
    min_median_qscore = float(guard_cfg.get("min_median_qscore", 10.0))
    max_chimeric_rate = float(guard_cfg.get("max_chimeric_rate", 0.25))
    min_mean_depth = float(guard_cfg.get("min_mean_depth", 10.0))
    require_mod_tags = bool(guard_cfg.get("require_mod_tags", True))

    bam_path = _find_sample_bam(sample_id, sample_path, sample_root)
    so, ref_len, total_reads, mapped_reads, supp_reads, mapped_bases, lengths, qscores, mod_codes = _scan_bam(
        bam_path
    )

    mapping_rate = (mapped_reads / total_reads) if total_reads > 0 else 0.0
    read_n50 = _compute_n50(lengths)
    median_qscore = float(statistics.median(qscores)) if qscores else 0.0
    chimeric_rate = (supp_reads / mapped_reads) if mapped_reads > 0 else 0.0
    mean_depth = (mapped_bases / ref_len) if ref_len > 0 else 0.0
    mod_tags_present = bool(mod_codes)

    failed_metrics: List[str] = []
    if not so:
        failed_metrics.append("coordinate_sorted")
    if mapping_rate < min_mapping_rate:
        failed_metrics.append("mapping_rate")
    if read_n50 < min_read_n50:
        failed_metrics.append("read_length_n50")
    if qscores and median_qscore < min_median_qscore:
        failed_metrics.append("median_qscore")
    if chimeric_rate > max_chimeric_rate:
        failed_metrics.append("chimeric_rate")
    if mean_depth < min_mean_depth:
        failed_metrics.append("mean_depth")
    if require_mod_tags and not mod_tags_present:
        failed_metrics.append("mod_tags_present")

    overall_pass = len(failed_metrics) == 0
    qc_path = sample_path / f"{sample_id}.alignment_qc.json"
    qc_payload = {
        "schema_name": "methylpipeline.nanopore_align_qc",
        "schema_version": "1.0.0",
        "exported_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sample_id": sample_id,
        "metrics_family": MetricsFamily.NANOPORE_LINEAR.value,
        "summary": {
            "total_reads": total_reads,
            "mapped_reads": mapped_reads,
            "supplementary_reads": supp_reads,
            "mapping_rate": round(mapping_rate, 6),
            "read_length_n50": read_n50,
            "median_qscore": round(median_qscore, 4),
            "chimeric_rate": round(chimeric_rate, 6),
            "mean_depth": round(mean_depth, 4),
            "mod_tags_present": mod_tags_present,
            "mod_codes_found": sorted(mod_codes),
        },
        "guardrails": {
            "overall_pass": overall_pass,
            "metrics_family": MetricsFamily.NANOPORE_LINEAR.value,
            "failed_metrics": failed_metrics,
            "mapping_rate": round(mapping_rate, 6),
            "read_length_n50": read_n50,
            "median_qscore": round(median_qscore, 4),
            "chimeric_rate": round(chimeric_rate, 6),
            "mean_depth": round(mean_depth, 4),
            "mod_tags_present": mod_tags_present,
        },
    }
    qc_path.write_text(json.dumps(qc_payload, indent=2) + "\n", encoding="utf-8")

    return {
        "sampleId": sample_id,
        "qcPath": str(qc_path),
        "guardrails": qc_payload["guardrails"],
        "nanoporeQcPass": overall_pass,
        "modCodesFound": sorted(mod_codes),
    }
