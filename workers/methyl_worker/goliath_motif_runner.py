"""Worker-side MIT GoliathAlign MojoMotifProfile runner."""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from methyl_worker.goliath_longread_align_runner import _resolve_goliath_align_command
from methyl_worker.goliath_mod_extract_runner import normalize_nanopore_contexts
from methyl_worker.handlers.common import resolve_reference_fasta
from methyl_worker.mojo_align_env import image_pin

logger = logging.getLogger(__name__)


def run_goliath_motif_profile(
    *,
    sample_id: str,
    sample_dir: str | Path,
    input_json: Mapping[str, Any],
    reference_fasta: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Run GoliathAlign MojoMotifProfile to emit {sample_id}.motifs.h5 + summary JSON."""
    sample_path = Path(sample_dir).expanduser().resolve()
    if not sample_path.is_dir():
        raise RuntimeError(f"sampleDir not found: {sample_path}")

    from methyl_utils.action_config_resolver import resolve_from_task_input

    step_cfg = resolve_from_task_input("goliath_motif_profile", input_json)
    mode, base_cmd = _resolve_goliath_align_command(step_cfg)

    ref_raw = reference_fasta or step_cfg.get("reference_fasta") or resolve_reference_fasta(dict(input_json))
    ref_path = Path(str(ref_raw)).expanduser().resolve()
    if not ref_path.is_file():
        raise RuntimeError(f"reference FASTA not found: {ref_path}")

    contexts = normalize_nanopore_contexts(
        step_cfg.get("mod_contexts") or step_cfg.get("contexts")
    )
    device = str(step_cfg.get("device") or "auto").strip().lower()
    if device not in {"auto", "nvidia", "amd", "cpu"}:
        device = "auto"

    known_motifs_raw = step_cfg.get("known_motifs_tsv")
    known_motifs: Optional[Path] = None
    if known_motifs_raw not in (None, "", False):
        known_motifs = Path(str(known_motifs_raw)).expanduser().resolve()
        if not known_motifs.is_file():
            raise RuntimeError(f"known_motifs_tsv not found: {known_motifs}")

    args: List[str] = [
        "MojoMotifProfile",
        "-sample_dir",
        str(sample_path),
        "-ref",
        str(ref_path),
        "-sample_id",
        sample_id,
        "-out_dir",
        str(sample_path),
        "-contexts",
        ",".join(contexts),
        "-device",
        device,
    ]
    if step_cfg.get("min_cov") is not None:
        args.extend(["-min_cov", str(int(step_cfg["min_cov"]))])
    if step_cfg.get("meth_threshold") is not None:
        args.extend(["-meth_threshold", str(float(step_cfg["meth_threshold"]))])
    if step_cfg.get("min_motif_sites") is not None:
        args.extend(["-min_motif_sites", str(int(step_cfg["min_motif_sites"]))])
    if step_cfg.get("min_motif_fraction") is not None:
        args.extend(["-min_motif_fraction", str(float(step_cfg["min_motif_fraction"]))])
    if known_motifs is not None:
        args.extend(["-known_motifs", str(known_motifs)])

    if mode == "docker":
        img = str(step_cfg.get("image") or image_pin()).strip()
        docker_args: List[str] = [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{sample_path}:/sample",
            "-v",
            f"{ref_path.parent}:/ref:ro",
        ]
        if known_motifs is not None:
            docker_args.extend(["-v", f"{known_motifs.parent}:/motifs:ro"])
        docker_args.extend(
            [
                img,
                "MojoMotifProfile",
                "-sample_dir",
                "/sample",
                "-ref",
                f"/ref/{ref_path.name}",
                "-sample_id",
                sample_id,
                "-out_dir",
                "/sample",
                "-contexts",
                ",".join(contexts),
                "-device",
                device,
            ]
        )
        if known_motifs is not None:
            docker_args.extend(["-known_motifs", f"/motifs/{known_motifs.name}"])
        cmd = docker_args
    else:
        cmd = [*base_cmd, *args]

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-600:]
        raise RuntimeError(f"MojoMotifProfile failed (rc={proc.returncode}): {tail}")

    motifs_h5 = sample_path / f"{sample_id}.motifs.h5"
    summary_json = sample_path / f"{sample_id}.motifs_summary.json"
    if not motifs_h5.is_file():
        raise RuntimeError(f"MojoMotifProfile did not write {motifs_h5}")

    n_discovered = 0
    n_known = 0
    if summary_json.is_file():
        summary = json.loads(summary_json.read_text(encoding="utf-8"))
        n_discovered = int(
            summary.get("n_motifs_discovered")
            or summary.get("n_motifs")
            or len(summary.get("motifs") or [])
        )
        n_known = int(summary.get("n_known_motifs_evaluated") or 0)

    return {
        "sampleId": sample_id,
        "motifsH5Path": str(motifs_h5),
        "summaryJsonPath": str(summary_json) if summary_json.is_file() else None,
        "n_motifs_discovered": n_discovered,
        "n_known_motifs_evaluated": n_known,
        "device": device,
    }
