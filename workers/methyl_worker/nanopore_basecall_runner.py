"""Optional pluggable POD5 basecaller hook for Nanopore SamplePrep.

GoliathOmics never bundles ONT Public License v1.0 code or weights. Operators who
ingest raw ``.pod5`` directories instead of MinKNOW ``MM``/``ML`` ``uBAM`` may
configure operator environment variables (``METHYL_NANOPORE_BASECALL_IMAGE``,
``METHYL_NANOPORE_BASECALL_BIN``, or ``METHYL_NANOPORE_BASECALL_CMD_TEMPLATE``)
to run their licensed basecaller. Task config cannot supply executables.
"""

from __future__ import annotations

import logging
import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from methyl_utils.local_align import local_align_dir
from methyl_utils.sample_arm_layout import sample_root_from_sample_dir

logger = logging.getLogger(__name__)

BASECALL_IMAGE_ENV = "METHYL_NANOPORE_BASECALL_IMAGE"
BASECALL_BIN_ENV = "METHYL_NANOPORE_BASECALL_BIN"
BASECALL_CMD_TEMPLATE_ENV = "METHYL_NANOPORE_BASECALL_CMD_TEMPLATE"


def basecall_plugin_available() -> bool:
    """True when an operator basecaller plugin env var is configured."""
    if os.environ.get(BASECALL_CMD_TEMPLATE_ENV, "").strip():
        return True
    if os.environ.get(BASECALL_IMAGE_ENV, "").strip() and shutil.which("docker"):
        return True
    binary = os.environ.get(BASECALL_BIN_ENV, "").strip()
    if binary and shutil.which(binary):
        return True
    return False


def _render_cmd_template(
    template: str,
    *,
    pod5_dir: Path,
    out_bam: Path,
    sample_id: str,
    model_name: str,
    mods: str,
) -> List[str]:
    """Render operator-only basecaller template without str.format attribute eval."""
    replacements = {
        "{pod5_dir}": str(pod5_dir),
        "{out_bam}": str(out_bam),
        "{ubam_path}": str(out_bam),
        "{sample_id}": sample_id,
        "{model}": model_name,
        "{mods}": mods,
    }
    rendered = template
    for token, value in replacements.items():
        rendered = rendered.replace(token, value)
    argv = shlex.split(rendered)
    if not argv:
        raise RuntimeError(f"{BASECALL_CMD_TEMPLATE_ENV} resolved to an empty command")
    exe = argv[0]
    if not (Path(exe).is_file() or shutil.which(exe)):
        raise RuntimeError(f"Configured {BASECALL_CMD_TEMPLATE_ENV} executable not found: {exe}")
    return argv


def _find_pod5_files(sample_dir: Path, sample_root: Optional[Path]) -> List[Path]:
    found: List[Path] = []
    seen: set[Path] = set()
    for base in (sample_root, sample_dir):
        if base is None or not base.is_dir():
            continue
        for p in sorted(base.rglob("*.pod5")):
            rp = p.resolve()
            if p.is_file() and rp not in seen:
                seen.add(rp)
                found.append(p)
    return found


def run_nanopore_basecall(
    *,
    sample_id: str,
    sample_dir: str | Path,
    input_json: Mapping[str, Any],
) -> Dict[str, Any]:
    """Execute the configured operator POD5 -> uBAM hook."""
    sample_path = Path(sample_dir).expanduser().resolve()
    if not sample_path.is_dir():
        raise RuntimeError(f"sampleDir not found: {sample_path}")
    raw_root = input_json.get("sampleRoot")
    sample_root = (
        Path(str(raw_root)).expanduser().resolve()
        if raw_root
        else sample_root_from_sample_dir(sample_path, sample_id)
    )

    pod5_files = _find_pod5_files(sample_path, sample_root)
    if not pod5_files:
        raise RuntimeError(
            f"sample.nanopore_basecall found no *.pod5 files under {sample_root} or {sample_path}"
        )

    from methyl_utils.action_config_resolver import resolve_from_task_input

    step_cfg = resolve_from_task_input("nanopore_basecall", input_json)
    out_dir = local_align_dir(sample_id, sample_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    ubam_path = out_dir / f"{sample_id}.ubam.bam"
    pod5_dir = pod5_files[0].parent

    # Security boundary: executable, container image, and command template must come
    # exclusively from operator-controlled environment variables, never task JSON config.
    cmd_template = os.environ.get(BASECALL_CMD_TEMPLATE_ENV, "").strip()
    image = os.environ.get(BASECALL_IMAGE_ENV, "").strip()
    binary = os.environ.get(BASECALL_BIN_ENV, "").strip()
    model_name = str(step_cfg.get("model") or "sup@v5,6mA,4mC_5mC").strip()
    mods = str(step_cfg.get("mods") or "6mA,4mC_5mC").strip()

    if cmd_template:
        cmd = _render_cmd_template(
            cmd_template,
            pod5_dir=pod5_dir,
            out_bam=ubam_path,
            sample_id=sample_id,
            model_name=model_name,
            mods=mods,
        )
        engine_label = str(step_cfg.get("engine") or "plugin_template")
    elif binary:
        if not shutil.which(binary):
            raise RuntimeError(f"Configured {BASECALL_BIN_ENV} not executable: {binary}")
        cmd = [binary, "--pod5-dir", str(pod5_dir), "--out-bam", str(ubam_path), "--model", model_name]
        engine_label = Path(binary).name
    elif image:
        if not shutil.which("docker"):
            raise RuntimeError("docker CLI required for METHYL_NANOPORE_BASECALL_IMAGE")
        cmd = [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{pod5_dir}:/in_pod5:ro",
            "-v",
            f"{out_dir}:/out_bam",
            image,
            "--pod5-dir",
            "/in_pod5",
            "--out-bam",
            f"/out_bam/{ubam_path.name}",
            "--model",
            model_name,
        ]
        engine_label = "docker_plugin"
    else:
        raise RuntimeError(
            "sample.nanopore_basecall requested (skipBasecall=false) but no operator "
            "basecaller plugin is configured (set METHYL_NANOPORE_BASECALL_IMAGE or "
            "METHYL_NANOPORE_BASECALL_BIN)."
        )

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-500:]
        raise RuntimeError(f"nanopore basecaller plugin failed (rc={proc.returncode}): {tail}")
    if not ubam_path.is_file() or ubam_path.stat().st_size == 0:
        raise RuntimeError(f"nanopore basecaller plugin did not produce {ubam_path}")

    return {
        "sampleId": sample_id,
        "ubamPath": str(ubam_path),
        "engine": engine_label[:64],
        "n_reads_basecalled": None,
    }
