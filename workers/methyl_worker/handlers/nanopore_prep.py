"""Nanopore sample-prep and bacterial motif/envelope in-process handlers."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any, Dict, List

from methyl_utils.local_align import local_align_dir
from methyl_utils.sample_arm_layout import sample_root_from_sample_dir

from ..sample_prep_log import append_sample_prep_log
from ..task_models.nanopore_prep_models import (
    DeleteNanoporeReadsTaskInput,
    DeleteNanoporeReadsTaskOutput,
    DownloadNanoporeReadsTaskInput,
    DownloadNanoporeReadsTaskOutput,
    GoliathLongReadAlignTaskInput,
    GoliathLongReadAlignTaskOutput,
    GoliathModExtractTaskInput,
    GoliathModExtractTaskOutput,
    GoliathMotifProfileTaskInput,
    GoliathMotifProfileTaskOutput,
    NanoporeAlignQcTaskInput,
    NanoporeAlignQcTaskOutput,
    NanoporeBasecallTaskInput,
    NanoporeBasecallTaskOutput,
    NanoporeGuardrailsOutput,
    ValidateModBamTaskInput,
    ValidateModBamTaskOutput,
)
from ..task_models.pipeline_models import (
    BacterialMotifCompareTaskInput,
    BacterialMotifCompareTaskOutput,
    BacterialNaturalEnvelopeTaskInput,
    BacterialNaturalEnvelopeTaskOutput,
)
from .common import resolve_reference_fasta
from .sample_prep import _drop_local_bam_on_failure

logger = logging.getLogger(__name__)

_NANOPORE_READ_GLOBS = (
    "*.bam",
    "*.bai",
    "*.fastq.gz",
    "*.fq.gz",
    "*.fastq",
    "*.fq",
)


def _handle_download_nanopore_reads(
    _capability: str, _action_name: str, input: DownloadNanoporeReadsTaskInput
) -> DownloadNanoporeReadsTaskOutput:
    from ..nanopore_source import (
        detect_nanopore_input_kind,
        download_nanopore_from_source,
    )

    sample_dir = Path(input.sampleDir)
    sample_id = input.sampleId
    sample_root = (
        Path(input.sampleRoot)
        if input.sampleRoot
        else sample_root_from_sample_dir(sample_dir, sample_id)
    )
    source = input.nanoporeSource or input.fastqSource
    if source is None:
        raise RuntimeError("sample.download_nanopore_reads requires nanoporeSource or fastqSource")

    downloaded = download_nanopore_from_source(
        source,
        sample_root,
        resolved_config=(
            input.resolvedConfig if isinstance(input.resolvedConfig, dict) else None
        ),
    )
    staged_dir = local_align_dir(sample_id, sample_dir) / "staged"
    if staged_dir.resolve() != sample_root.resolve():
        sample_root_resolved = sample_root.resolve()
        staged_paths: List[str] = []
        for raw in downloaded:
            src = Path(raw)
            if src.name.lower().endswith((".bam", ".bai")) and src.is_file():
                try:
                    rel = src.resolve().relative_to(sample_root_resolved)
                except ValueError:
                    rel = Path(src.name)
                dst = (staged_dir / rel).resolve()
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
                staged_paths.append(str(dst))
            else:
                staged_paths.append(raw)
        downloaded = staged_paths

    input_kind = detect_nanopore_input_kind(downloaded)
    append_sample_prep_log(
        sample_dir,
        sample_id=sample_id,
        action="sample.download_nanopore_reads",
        capability=_capability,
        attempt=1,
        reason=f"Download Nanopore {input_kind} reads into {sample_root}",
        inputs={"inputKind": input_kind},
        outputs={"n_files": len(downloaded)},
        workflow_node_key="download_nanopore_reads",
    )
    return DownloadNanoporeReadsTaskOutput(
        status="ok",
        sampleId=sample_id,
        sampleDir=str(sample_dir),
        downloadedFiles=list(downloaded),
        n_files=len(downloaded),
        inputKind=input_kind,  # type: ignore[arg-type]
    )


def _handle_nanopore_basecall(
    _capability: str, _action_name: str, input: NanoporeBasecallTaskInput
) -> NanoporeBasecallTaskOutput:
    from ..nanopore_basecall_runner import run_nanopore_basecall

    input_json: Dict[str, Any] = input.model_dump(mode="json")
    result = run_nanopore_basecall(
        sample_id=input.sampleId,
        sample_dir=input.sampleDir,
        input_json=input_json,
    )
    append_sample_prep_log(
        Path(input.sampleDir),
        sample_id=input.sampleId,
        action="sample.nanopore_basecall",
        capability=_capability,
        attempt=1,
        reason="Pluggable POD5 basecalling hook",
        inputs={},
        outputs=result,
        workflow_node_key=input.workflowNodeKey or "nanopore_basecall",
    )
    return NanoporeBasecallTaskOutput(status="ok", **result)


def _handle_goliath_longread_align(
    _capability: str, _action_name: str, input: GoliathLongReadAlignTaskInput
) -> GoliathLongReadAlignTaskOutput:
    with _drop_local_bam_on_failure(input.sampleId, input.sampleDir):
        from ..goliath_longread_align_runner import run_goliath_longread_align

        input_json: Dict[str, Any] = input.model_dump(mode="json")
        step_cfg = input.resolvedConfig if isinstance(input.resolvedConfig, dict) else {}
        ref_raw = step_cfg.get("reference_fasta") or resolve_reference_fasta(input_json)
        result = run_goliath_longread_align(
            sample_id=input.sampleId,
            sample_dir=input.sampleDir,
            reference_fasta=ref_raw,
            input_json=input_json,
        )
        append_sample_prep_log(
            Path(input.sampleDir),
            sample_id=input.sampleId,
            action="sample.goliath_longread_align",
            capability=_capability,
            attempt=1,
            reason="GoliathAlign MojoLongReadAlign linear alignment",
            inputs={"device": result.get("device"), "mapper": result.get("mapper")},
            outputs=result,
            workflow_node_key=input.workflowNodeKey or "goliath_longread_align",
        )
        return GoliathLongReadAlignTaskOutput(status="ok", **result)


def _handle_validate_mod_bam(
    _capability: str, _action_name: str, input: ValidateModBamTaskInput
) -> ValidateModBamTaskOutput:
    with _drop_local_bam_on_failure(input.sampleId, input.sampleDir):
        from ..nanopore_qc_runner import run_validate_mod_bam

        input_json: Dict[str, Any] = input.model_dump(mode="json")
        result = run_validate_mod_bam(
            sample_id=input.sampleId,
            sample_dir=input.sampleDir,
            input_json=input_json,
        )
        append_sample_prep_log(
            Path(input.sampleDir),
            sample_id=input.sampleId,
            action="sample.validate_mod_bam",
            capability=_capability,
            attempt=1,
            reason="Validate pre-aligned linear modBAM",
            inputs={},
            outputs=result,
            workflow_node_key=input.workflowNodeKey or "validate_mod_bam",
        )
        return ValidateModBamTaskOutput(status="ok", **result)


def _handle_nanopore_align_qc(
    _capability: str, _action_name: str, input: NanoporeAlignQcTaskInput
) -> NanoporeAlignQcTaskOutput:
    with _drop_local_bam_on_failure(input.sampleId, input.sampleDir):
        from ..nanopore_qc_runner import run_nanopore_align_qc

        input_json: Dict[str, Any] = input.model_dump(mode="json")
        result = run_nanopore_align_qc(
            sample_id=input.sampleId,
            sample_dir=input.sampleDir,
            input_json=input_json,
        )
        guard_model = NanoporeGuardrailsOutput.model_validate(result["guardrails"])
        append_sample_prep_log(
            Path(input.sampleDir),
            sample_id=input.sampleId,
            action="sample.nanopore_align_qc",
            capability=_capability,
            attempt=1,
            reason="Nanopore single-end long-read alignment QC",
            inputs={},
            outputs={
                "qcPath": result["qcPath"],
                "overallPass": guard_model.overall_pass,
            },
            workflow_node_key=input.workflowNodeKey or "nanopore_align_qc",
        )
        return NanoporeAlignQcTaskOutput(
            status="ok",
            sampleId=result["sampleId"],
            qcPath=result["qcPath"],
            guardrails=guard_model,
            nanoporeQcPass=bool(result["nanoporeQcPass"]),
            modCodesFound=list(result.get("modCodesFound") or []),
        )


def _handle_goliath_mod_extract(
    _capability: str, _action_name: str, input: GoliathModExtractTaskInput
) -> GoliathModExtractTaskOutput:
    with _drop_local_bam_on_failure(input.sampleId, input.sampleDir):
        from ..goliath_mod_extract_runner import run_goliath_mod_extract

        input_json: Dict[str, Any] = input.model_dump(mode="json")
        project = input.projectPath or input.project
        result = run_goliath_mod_extract(
            sample_id=input.sampleId,
            sample_dir=input.sampleDir,
            input_json=input_json,
            project=str(project) if project else None,
        )
        append_sample_prep_log(
            Path(input.sampleDir),
            sample_id=input.sampleId,
            action="sample.goliath_mod_extract",
            capability=_capability,
            attempt=1,
            reason="GoliathExtractor --mod-bam strand-preserved extraction",
            inputs={"contexts": result.get("contextsExtracted")},
            outputs={"n_h5_files": result.get("n_h5_files")},
            workflow_node_key=input.workflowNodeKey or "goliath_mod_extract",
        )
        return GoliathModExtractTaskOutput(status="ok", **result)


def _handle_goliath_motif_profile(
    _capability: str, _action_name: str, input: GoliathMotifProfileTaskInput
) -> GoliathMotifProfileTaskOutput:
    from ..goliath_motif_runner import run_goliath_motif_profile

    input_json: Dict[str, Any] = input.model_dump(mode="json")
    result = run_goliath_motif_profile(
        sample_id=input.sampleId,
        sample_dir=input.sampleDir,
        input_json=input_json,
        reference_fasta=input.referenceFasta,
    )
    append_sample_prep_log(
        Path(input.sampleDir),
        sample_id=input.sampleId,
        action="sample.goliath_motif_profile",
        capability=_capability,
        attempt=1,
        reason="GoliathAlign MojoMotifProfile RM motif profiling",
        inputs={"device": result.get("device")},
        outputs={
            "n_motifs_discovered": result.get("n_motifs_discovered"),
            "n_known_motifs_evaluated": result.get("n_known_motifs_evaluated"),
        },
        workflow_node_key=input.workflowNodeKey or "goliath_motif_profile",
    )
    return GoliathMotifProfileTaskOutput(status="ok", **result)


def _handle_delete_nanopore_reads(
    _capability: str, _action_name: str, input: DeleteNanoporeReadsTaskInput
) -> DeleteNanoporeReadsTaskOutput:
    sample_dir = Path(input.sampleDir)
    sample_id = input.sampleId
    root = (
        Path(input.sampleRoot)
        if input.sampleRoot
        else sample_root_from_sample_dir(sample_dir, sample_id)
    )
    globs = list(_NANOPORE_READ_GLOBS)
    if not input.keepPod5:
        globs.append("*.pod5")

    removed = 0
    seen: set[str] = set()
    roots = [root, sample_dir]
    if sample_id:
        roots.append(local_align_dir(sample_id, sample_dir))
    for base in roots:
        if not base.is_dir():
            continue
        key = str(base.resolve()) if base.exists() else str(base)
        if key in seen:
            continue
        seen.add(key)
        for pattern in globs:
            for path in base.rglob(pattern):
                if path.is_file():
                    path.unlink(missing_ok=True)
                    removed += 1
    return DeleteNanoporeReadsTaskOutput(
        status="ok",
        sampleId=sample_id or root.name,
        deleted=True,
        n_files_removed=removed,
    )


def _handle_bacterial_motif_compare(
    _capability: str, _action_name: str, input: BacterialMotifCompareTaskInput
) -> BacterialMotifCompareTaskOutput:
    from methyl_utils import load_project
    from methyl_utils.action_config_resolver import resolve_for_project
    from omics_features.bacterial_motif import run_bacterial_motif_compare

    project = input.projectPath or input.project
    if not project:
        raise RuntimeError("pipeline.bacterial_motif_compare requires projectPath or project")
    output_dir = input.outputDir
    if not output_dir:
        raise RuntimeError("pipeline.bacterial_motif_compare requires outputDir")

    project_obj = load_project(str(project))
    cfg = dict(
        resolve_for_project(
            "bacterial_motif",
            project_obj,
            resolved_config_path=input.resolvedConfigPath,
            step_override=input.stepOverride,
        )
    )
    result = run_bacterial_motif_compare(
        project_path=str(project),
        output_dir=output_dir,
        comparison=input.comparison,
        config=cfg,
    )
    return BacterialMotifCompareTaskOutput(
        status="ok",
        comparison=result.get("comparison"),
        control_label=result.get("control_label"),
        disease_label=result.get("disease_label"),
        n_control=int(result.get("n_control") or 0),
        n_disease=int(result.get("n_disease") or 0),
        n_motifs_compared=int(result.get("n_motifs_compared") or 0),
        n_differential_motifs=int(result.get("n_differential_motifs") or 0),
        n_phasevarion_motifs=int(result.get("n_phasevarion_motifs") or 0),
        n_gain_motifs=int(result.get("n_gain_motifs") or 0),
        n_loss_motifs=int(result.get("n_loss_motifs") or 0),
        cross_strain_mode=bool(result.get("cross_strain_mode", False)),
        balanced_accuracy=result.get("balanced_accuracy"),
        motif_compare_csv=result.get("motif_compare_csv"),
        results_json=result.get("results_json"),
    )


def _handle_bacterial_natural_envelope(
    _capability: str, _action_name: str, input: BacterialNaturalEnvelopeTaskInput
) -> BacterialNaturalEnvelopeTaskOutput:
    from methyl_utils import load_project
    from methyl_utils.action_config_resolver import resolve_for_project
    from omics_features.bacterial_envelope import run_bacterial_natural_envelope

    project = input.projectPath or input.project
    if not project:
        raise RuntimeError("pipeline.bacterial_natural_envelope requires projectPath or project")
    project_obj = load_project(str(project))
    output_dir = input.outputDir
    if not output_dir:
        output_dir = str(Path(project_obj.get_project_root()) / "bacterial_natural_envelope")

    cfg = dict(
        resolve_for_project(
            "bacterial_envelope",
            project_obj,
            resolved_config_path=input.resolvedConfigPath,
            step_override=input.stepOverride,
        )
    )
    result = run_bacterial_natural_envelope(
        project_path=str(project),
        output_dir=output_dir,
        comparison=input.comparison,
        config=cfg,
    )
    return BacterialNaturalEnvelopeTaskOutput(
        status="ok",
        n_train=int(result.get("n_train") or 0),
        n_holdout=int(result.get("n_holdout") or 0),
        n_query=int(result.get("n_query") or 0),
        n_query_outside=int(result.get("n_query_outside") or 0),
        n_query_abstain=int(result.get("n_query_abstain") or 0),
        holdout_in_envelope_rate=result.get("holdout_in_envelope_rate"),
        holdout_abstain_rate=result.get("holdout_abstain_rate"),
        holdout_false_alarm_rate=result.get("holdout_false_alarm_rate"),
        claim_boundary=result.get("claim_boundary"),
        scores_csv=result.get("scores_csv"),
        summary_json=result.get("summary_json"),
    )
