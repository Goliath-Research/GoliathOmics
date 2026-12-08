"""GoliathExtractor ``--mod-bam`` runner for strand-preserved m6A/m4C/5mC HDF5."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from methyl_utils.goliath_extractor import (
    DEFAULT_EXTRACTOR_CLI,
    resolve_extractor_bin_env,
)
from methyl_utils.local_align import find_local_bam, local_extract_dir
from methyl_utils.pipeline_config import CANONICAL_METHYLATION_CONTEXTS
from methyl_worker.extract_runner import _materialize_chrom_mapping
from methyl_worker.handlers.common import resolve_reference_fasta
from methyl_worker.work_share import copy_to_work, share_work_tree

logger = logging.getLogger(__name__)

ALLOWED_NANOPORE_CONTEXTS = frozenset({"m6A", "m4C", "5mC", "5hmC"})
DEFAULT_NANOPORE_CONTEXTS: tuple[str, ...] = ("m6A", "m4C", "5mC")


def normalize_nanopore_contexts(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return DEFAULT_NANOPORE_CONTEXTS
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.replace(",", " ").split() if p.strip()]
    elif isinstance(raw, (list, tuple)):
        parts = [str(p).strip() for p in raw if str(p).strip()]
    else:
        raise RuntimeError(f"goliath_mod_extract.contexts must be a list/string, got {raw!r}")
    if not parts:
        return DEFAULT_NANOPORE_CONTEXTS
    seen: set[str] = set()
    ordered: List[str] = []
    for item in parts:
        canon = CANONICAL_METHYLATION_CONTEXTS.get(item.lower())
        if canon is None or canon not in ALLOWED_NANOPORE_CONTEXTS:
            raise RuntimeError(
                f"Unsupported Nanopore modification context {item!r} "
                f"(allowed: {sorted(ALLOWED_NANOPORE_CONTEXTS)})"
            )
        if canon not in seen:
            seen.add(canon)
            ordered.append(canon)
    return tuple(ordered)


def _contigs_from_bam(bam_path: Path) -> List[str]:
    try:
        import pysam  # type: ignore

        with pysam.AlignmentFile(str(bam_path), "rb", check_sq=False) as bam:
            sq = bam.header.to_dict().get("SQ") or []
            return [str(entry["SN"]) for entry in sq if entry.get("SN")]
    except Exception:
        pass
    samtools = shutil.which("samtools")
    if samtools:
        proc = subprocess.run([samtools, "view", "-H", str(bam_path)], capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            names: List[str] = []
            for line in proc.stdout.splitlines():
                if line.startswith("@SQ"):
                    for tok in line.split("\t"):
                        if tok.startswith("SN:"):
                            names.append(tok[3:])
            return names
    return []


def run_goliath_mod_extract(
    *,
    sample_id: str,
    sample_dir: str | Path,
    input_json: Mapping[str, Any],
    project: Optional[str] = None,
) -> Dict[str, Any]:
    """Run ``goliath-extractor --mod-bam`` into local scratch and publish HDF5s."""
    sample_path = Path(sample_dir).expanduser().resolve()
    sample_path.mkdir(parents=True, exist_ok=True)

    from methyl_utils.action_config_resolver import resolve_from_task_input

    regulatory: Dict[str, Any] = {}
    project_chroms: List[str] = []
    if project:
        from methyl_utils import load_project

        proj_obj = load_project(str(project))
        regulatory = proj_obj.get_regulatory_config()
        project_chroms = [str(c) for c in (proj_obj.chromosomes or ())]

    step_cfg = resolve_from_task_input("goliath_mod_extract", input_json, regulatory=regulatory)
    contexts = normalize_nanopore_contexts(step_cfg.get("contexts") or step_cfg.get("mod_contexts"))

    bam_path = find_local_bam(sample_id, sample_path)
    if bam_path is None:
        direct = sample_path / f"{sample_id}.bam"
        if direct.is_file() and direct.stat().st_size > 0:
            bam_path = direct
        else:
            bams = sorted(p for p in sample_path.glob("*.bam") if p.is_file())
            if bams:
                bam_path = bams[0]
    if bam_path is None:
        raise RuntimeError(f"Aligned BAM not found for {sample_id} in local scratch or {sample_path}")

    ref_raw = step_cfg.get("reference_fasta") or resolve_reference_fasta(dict(input_json))
    ref_fasta = Path(str(ref_raw)).expanduser().resolve()
    if not ref_fasta.is_file():
        raise RuntimeError(f"reference FASTA not found: {ref_fasta}")

    chroms = list(step_cfg.get("chromosomes") or project_chroms or _contigs_from_bam(bam_path))
    if not chroms:
        raise RuntimeError("No contigs resolved from project, resolvedConfig, or BAM @SQ header")

    chrom_mapping = _materialize_chrom_mapping(
        sample_path,
        step_cfg.get("chrom_mapping"),
        chroms,
        ref_fasta,
        step_cfg,
    )

    extractor_bin = str(
        step_cfg.get("extractor_bin") or resolve_extractor_bin_env() or DEFAULT_EXTRACTOR_CLI
    ).strip()
    resolved_bin = shutil.which(extractor_bin) or extractor_bin

    # Subdir named for sample_id so GoliathExtractor path_basename(out_dir)
    # emits {sample_id}.extraction_manifest.json and matching sample metadata.
    work_out = local_extract_dir(sample_id, sample_path) / sample_id
    shutil.rmtree(work_out, ignore_errors=True)
    work_out.mkdir(parents=True, exist_ok=True)

    cmd: List[str] = [
        resolved_bin,
        "--mod-bam",
        "--mod-contexts",
        ",".join(contexts),
        "--chrom-mapping",
        str(chrom_mapping),
        "--output-dir",
        str(work_out),
    ]
    if step_cfg.get("min_mapq") is not None:
        cmd.extend(["--min-mapq", str(int(step_cfg["min_mapq"]))])
    if step_cfg.get("min_cov") is not None:
        cmd.extend(["--min-cov", str(int(step_cfg["min_cov"]))])
    if step_cfg.get("cap_cov") is not None:
        cmd.extend(["--cap-cov", str(int(step_cfg["cap_cov"]))])
    if step_cfg.get("mod_threshold") is not None:
        cmd.extend(["--mod-threshold", str(float(step_cfg["mod_threshold"]))])
    if step_cfg.get("canonical_threshold") is not None:
        cmd.extend(["--canonical-threshold", str(float(step_cfg["canonical_threshold"]))])
    if step_cfg.get("threads") is not None:
        cmd.extend(["--threads", str(int(step_cfg["threads"]))])
    cmd.extend([str(bam_path), str(ref_fasta)])

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-600:]
        raise RuntimeError(f"goliath-extractor --mod-bam failed (rc={proc.returncode}): {tail}")

    published_h5: List[str] = []
    if work_out.resolve() != sample_path.resolve():
        for src in sorted(work_out.iterdir()):
            if not src.is_file():
                continue
            dst = sample_path / src.name
            copy_to_work(src, dst)
            if dst.name.endswith(".h5"):
                published_h5.append(str(dst))
        share_work_tree(sample_path)
    else:
        published_h5 = [str(p) for p in sorted(sample_path.glob("*.h5")) if p.is_file()]

    manifest_path = sample_path / f"{sample_id}.extraction_manifest.json"
    contexts_found = list(contexts)
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            meta_ctx = (manifest.get("metadata") or {}).get("contexts_extracted")
            if isinstance(meta_ctx, list) and meta_ctx:
                contexts_found = [str(c) for c in meta_ctx]
        except (OSError, json.JSONDecodeError):
            pass

    return {
        "sampleId": sample_id,
        "h5Files": published_h5,
        "n_h5_files": len(published_h5),
        "contextsExtracted": contexts_found,
        "extractionManifestPath": str(manifest_path) if manifest_path.is_file() else None,
    }
