"""Strict Pydantic models for sample-prep workflow actions."""

from __future__ import annotations

from typing import List, Literal, Optional

from methyl_domain.fastq_storage import FastqSourceLocation
from methyl_domain.sample_storage import SampleDestinationLocation
from pydantic import BaseModel, ConfigDict, Field

from .base import ActionOutputBase, BoundedCode, BoundedPath, BoundedStr, CodedSampleId


class DownloadFastqTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "SampleDownloadFastq"
    sampleId: CodedSampleId
    sampleDir: str
    sampleRoot: Optional[str] = Field(
        default=None,
        description=(
            "Sample identity root (/work/samples/{sampleId}) for FASTQ download and "
            "the sample-scoped CAAS store. Alignment products use sampleDir (arm leaf)."
        ),
    )
    fastqSource: FastqSourceLocation
    projectPath: Optional[str] = Field(
        default=None,
        description="Study project path for provenance/logging only; not a config source.",
    )
    executionScopeId: Optional[str] = Field(
        default=None,
        description="Baked execution scope id from instance finalize (provenance).",
    )
    resolvedConfig: Optional[dict] = Field(
        default=None,
        description="Merged actionConfig slice (may include storage_transfer knobs).",
    )


class ParabricksStepConfig(BaseModel):
    """Operator-tunable linear Align knobs (actionConfig.parabricks).

    ``engine=mojo`` (default) uses GoliathAlign ``MojoFq2bamMeth`` in the
    public ``goliath-worker`` image (NVIDIA/AMD/CPU via ``align_device``).
    ``engine=parabricks`` keeps optional NVIDIA Clara ``fq2bam_meth``.
    """

    model_config = ConfigDict(extra="forbid")

    engine: Optional[Literal["parabricks", "mojo"]] = Field(
        default=None,
        description=(
            "Linear Align implementation: 'mojo' (GoliathAlign MojoFq2bamMeth, portable "
            "default) or 'parabricks' (optional NVIDIA Clara fq2bam_meth fallback). "
            "Operator-set per site/profile."
        ),
    )
    align_device: Optional[Literal["auto", "cpu", "nvidia", "amd"]] = Field(
        default=None,
        description=(
            "Mojo portable device when engine=mojo: auto|cpu|nvidia|amd. "
            "Operator-set per site/profile. Ignored for Clara."
        ),
    )
    image: Optional[str] = Field(
        default=None,
        description=(
            "Docker image for Align. Public ghcr.io/goliath-research/goliath-worker:latest "
            "when engine=mojo; Clara NGC tag when engine=parabricks."
        ),
    )
    bwa_threads: Optional[int] = Field(
        default=None,
        ge=1,
        description="BWA / MojoFq2bamMeth CPU thread pool. Operator-set per site/profile.",
    )
    gpu_flags: Optional[str] = Field(
        default=None,
        description="Docker GPU flags for Clara (e.g. '--gpus all'). Operator-set per site.",
    )
    alignment_mode: Optional[str] = Field(
        default=None,
        description="Must be linear when this section is used for SamplePrep linear arm.",
    )
    reference_fasta: Optional[str] = Field(
        default=None,
        description="Linear GRCh38 FASTA path. Usually from site reference_genome.fasta.",
    )
    mojo_image: Optional[str] = Field(
        default=None,
        description=(
            "Optional override image when engine=mojo "
            "(else image or ghcr.io/goliath-research/goliath-worker:latest)."
        ),
    )
    write_methylation_tags: Optional[bool] = Field(
        default=None,
        description=(
            "When true, MojoFq2bamMeth writes XM:Z/XG:Z methylation tags "
            "(METHYLGRAPHER_WRITE_METH_TAGS). Operator-set per procedure/profile. "
            "Clara fq2bam_meth uses sequence+XG fallback when tags are absent."
        ),
    )
    library_protocol: Optional[str] = Field(
        default=None,
        description=(
            "Optional library protocol hint (e.g. 'wgbs', 'wgbs_linear', 'emseq') "
            "forwarded to GoliathAlign MojoFq2bamMeth."
        ),
    )


class ParabricksFq2bamTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "ParabricksFq2Bam"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = Field(
        default=None,
        description="Study project path for provenance/logging only; not a config source.",
    )
    project: Optional[str] = Field(
        default=None,
        description="Legacy alias of projectPath from older input templates (provenance only).",
    )
    executionScopeId: Optional[str] = Field(
        default=None,
        description="Baked execution scope id from instance finalize (provenance).",
    )
    resolvedConfig: Optional[ParabricksStepConfig] = Field(
        default=None,
        description="Merged actionConfig.parabricks baked at instance configuration.",
    )
    forceRealign: Optional[bool] = None
    alignmentPass: Optional[str] = None
    remediationReason: Optional[str] = None
    workflowNodeKey: Optional[str] = None
    stageFastqs: Optional[Literal["local"]] = Field(
        default=None,
        description=(
            "When 'local', copy the resolved FASTQ pair (trimmed when present) from "
            "/work into the worker-local BAM dir and align from there; freed by "
            "delete_bam / failed-task cleanup."
        ),
    )


class ParabricksGiraffeTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "ParabricksGiraffe"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = Field(
        default=None,
        description="Study project path for provenance/logging only; not a config source.",
    )
    project: Optional[str] = Field(
        default=None,
        description="Legacy alias of projectPath from older input templates (provenance only).",
    )
    executionScopeId: Optional[str] = Field(
        default=None,
        description="Baked execution scope id from instance finalize (provenance).",
    )
    resolvedConfig: Optional[dict] = Field(
        default=None,
        description="Merged actionConfig.parabricks baked at instance configuration.",
    )
    forceRealign: Optional[bool] = None
    alignmentPass: Optional[str] = None
    remediationReason: Optional[str] = None
    workflowNodeKey: Optional[str] = None
    stageFastqs: Optional[Literal["local"]] = Field(
        default=None,
        description=(
            "When 'local', copy the resolved FASTQ pair (trimmed when present) from "
            "/work into the worker-local BAM dir and align from there; freed by "
            "delete_bam / failed-task cleanup."
        ),
    )


class MethylGrapherGraphIndexFiles(BaseModel):
    """One converted-graph Giraffe index set (C2T or G2A)."""

    model_config = ConfigDict(extra="forbid")

    gbz: Optional[str] = Field(default=None, description="Path to .gbz graph index")
    dist: Optional[str] = Field(default=None, description="Path to Giraffe .dist index")
    min: Optional[str] = Field(
        default=None, description="Path to Giraffe minimizer (.min / .withzip.min)"
    )
    zipcodes: Optional[str] = Field(default=None, description="Path to Giraffe zipcodes index")


class MethylGrapherReadLevelConfig(BaseModel):
    """Read-level pattern extraction knobs under actionConfig.methylgrapher_wgbs.read_level."""

    model_config = ConfigDict(extra="forbid")

    enabled: Optional[bool] = Field(
        default=None,
        description="Enable read-level / pattern extraction. Operator-set per site/profile.",
    )
    tile_size: Optional[int] = Field(
        default=None,
        ge=1,
        description="Pattern tile size (bp). Operator-set per site/profile.",
    )
    gaf_patterns: Optional[bool] = Field(
        default=None,
        description=(
            "Scan alignment.gaf for read-level patterns. Mojo GAFs are multi-GB; "
            "set false to use marginal_surrogate tiles after CG H5 write. "
            "Operator-set under actionConfig.methylgrapher_wgbs.read_level / "
            "methyl_extract.read_level (site/profile)."
        ),
    )


class MethylGrapherWgbsStepConfig(BaseModel):
    """Operator-tunable methylGrapher WGBS pangenome knobs (actionConfig.methylgrapher_wgbs).

    Asset paths are site-pinned under ``/work/genomes/pangenome/.../d9-bs/...`` and
    baked into task ``resolvedConfig`` at instance configuration. Workers must not
    re-read site/profile manifests for these values when ``resolvedConfig`` is present.
    """

    model_config = ConfigDict(extra="forbid")

    alignment_mode: Optional[str] = Field(
        default=None,
        description="Must be pangenome_wgbs when this section is used. Set at site/profile/procedure.",
    )
    directional: Optional[bool] = Field(
        default=None,
        description="Directional WGBS library (methylGrapher -directional). Operator-set per site/profile.",
    )
    engine: Optional[str] = Field(
        default=None,
        description=(
            "methylGrapher/GoliathAlign implementation: 'python' (legacy fallback) or 'mojo' "
            "(canonical ghcr.io/goliath-research/goliath-worker:latest). "
            "Operator-set per site/profile. Default when unset: python."
        ),
    )
    align_engine: Optional[str] = Field(
        default=None,
        description=(
            "Align map backend for dual-graph GAF: 'cpu_vg' (stock vg giraffe GAF), "
            "'mojo_giraffe' (Mojo GBZ/GFA→GAF), or 'gpu_giraffe' (prefers Mojo GBZ "
            "when packs/READY allow; else vg_autoscale). Operator-set per site/profile "
            "via actionConfig.methylgrapher_wgbs (baked into resolvedConfig)."
        ),
    )
    gpu_giraffe_fallback: Optional[str] = Field(
        default=None,
        description=(
            "When align_engine=gpu_giraffe: 'mojo' (prefer Mojo GBZ) or 'vg' "
            "(force vg_autoscale). Operator-set per site/profile."
        ),
    )
    giraffe_device: Optional[str] = Field(
        default=None,
        description=(
            "Mojo Giraffe device selector: auto|cpu|nvidia|amd. "
            "Operator-set per site/profile. Alias of align_device."
        ),
    )
    align_device: Optional[str] = Field(
        default=None,
        description=(
            "Portable Align device (dual-Align contract): auto|cpu|nvidia|amd. "
            "Used when giraffe_device unset. Operator-set per site/profile."
        ),
    )
    mojo_giraffe_ready: Optional[bool] = Field(
        default=None,
        description=(
            "When false, force vg_autoscale under gpu_giraffe. When true/omit, image "
            "default-on Mojo GBZ path. Operator-set per site/profile."
        ),
    )
    mojo_segments_cache: Optional[str] = Field(
        default=None,
        description=(
            "Directory of dense Mojo segment packs (* .mojo_segments). "
            "Operator-set per site (e.g. /work/cache/mojo_segments)."
        ),
    )
    modular_cache_dir: Optional[str] = Field(
        default=None,
        description="Writable Mojo/MODULAR cache inside the container (e.g. /tmp/modular_cache).",
    )
    qc_bam_engine: Optional[str] = Field(
        default=None,
        description=(
            "QC BAM remap engine: 'mojo' (MojoGiraffe→linear BAM packaging) or 'vg' "
            "(vg giraffe -o BAM --ref-paths). When unset and engine=mojo, treat as mojo; "
            "else vg. Operator-set per site/profile."
        ),
    )
    qc_bam_fallback: Optional[str] = Field(
        default=None,
        description=(
            "When qc_bam_engine=mojo and Mojo QC fails: 'error' (fail closed, no vg) "
            "or 'vg' (legacy multi-hour vg giraffe BAM). When unset and engine is mojo, "
            "treat as 'error'. Operator-set per site/profile."
        ),
    )
    dual_graph_parallel: Optional[bool] = Field(
        default=None,
        description=(
            "When true, run C2T∥G2A Align maps concurrently. When false/unset on "
            "nvidia|amd DeviceContext engines, serialize haplotypes (avoids dual "
            "CUDA context crashes). Operator-set per site/profile."
        ),
    )
    conversion_rate_enabled: Optional[bool] = Field(
        default=None,
        description=(
            "Run Mojo ConversionRate after MethylCall when lambda spike-in assets exist; "
            "write bisulfite_conversion.json for methyl_qc. Operator-set per site/profile."
        ),
    )
    conversion_rate_sidecar: Optional[str] = Field(
        default=None,
        description=(
            "Basename for bisulfite conversion sidecar under sampleDir "
            "(default bisulfite_conversion.json)."
        ),
    )
    threads: Optional[int] = Field(
        default=None,
        ge=1,
        description=(
            "Worker threads for methylGrapher/vg. Operator-set per site/profile. "
            "Stock python MethylCall: keep <=16 to avoid dual in-memory GFA. "
            "engine=mojo forces a single GFA worker so higher -t is safe for RAM."
        ),
    )
    batch_size: Optional[int] = Field(
        default=None,
        ge=1,
        description="MethylCall -batch_size. Operator-set per site/profile.",
    )
    linear_cpg_tsv: Optional[str] = Field(
        default=None,
        description=(
            "Optional pre-projected GRCh38 chrom/pos/mC/uC TSV. When unset, extract "
            "projects MergeCpG graph.cpg.tsv onto GRCh38#0 paths from {index_prefix}.wl.gfa."
        ),
    )
    wl_gfa: Optional[str] = Field(
        default=None,
        description=(
            "Optional override for PrepareGenome {index_prefix}.wl.gfa (MethylCall + "
            "GRCh38 path projection). Defaults to {index_prefix}.wl.gfa beside the bundle."
        ),
    )
    image: Optional[str] = Field(
        default=None,
        description="Pinned methylGrapher(+vg) Docker image ref/digest. Or METHYL_METHYLGRAPHER_IMAGE.",
    )
    image_digest: Optional[str] = Field(
        default=None,
        description="Optional immutable digest recorded in CAAS fingerprints / provenance.",
    )
    methylgrapher_version: Optional[str] = Field(
        default=None,
        description="Pinned methylGrapher version string for provenance / CAAS.",
    )
    vg_version: Optional[str] = Field(
        default=None,
        description="Pinned vg version string for provenance / CAAS (must match index builder).",
    )
    index_prefix: Optional[str] = Field(
        default=None,
        description="PrepareGenome-style index prefix under the BS bundle (e.g. .../hprc-d9-bs).",
    )
    c2t: Optional[MethylGrapherGraphIndexFiles] = Field(
        default=None, description="C-to-T converted graph Giraffe indexes."
    )
    g2a: Optional[MethylGrapherGraphIndexFiles] = Field(
        default=None, description="G-to-A converted graph Giraffe indexes."
    )
    original_gbz: Optional[str] = Field(
        default=None,
        description="Unconverted graph GBZ used for MethylCall / coordinate provenance.",
    )
    ref_paths: Optional[str] = Field(
        default=None, description="GRCh38 ref-paths file for surjection / linear coordinates."
    )
    cpg_tsv: Optional[str] = Field(
        default=None, description="methylGrapher {prefix}cpg.tsv (graph CpG registry)."
    )
    node_replacement_json: Optional[str] = Field(
        default=None, description="Optional node-replacement JSON from PrepareGenome."
    )
    linear_ref_fasta: Optional[str] = Field(
        default=None,
        description="Linear GRCh38 FASTA matching ref_paths (QC BAM / extraction contracts).",
    )
    cg_only: Optional[bool] = Field(
        default=None, description="MethylCall -cg_only. Operator-set per site/profile."
    )
    read_level: Optional[MethylGrapherReadLevelConfig] = Field(
        default=None,
        description="Read-level pattern extraction knobs. Operator-set per site/profile.",
    )
    contexts: Optional[List[str]] = Field(
        default=None, description="Methylation contexts to emit as {chrom}-{ctx}.h5 (e.g. CG)."
    )


class MethylGrapherWgbsAlignTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "MethylGrapherWgbsAlign"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = Field(
        default=None,
        description="Legacy alias of projectPath from older input templates (provenance only).",
    )
    executionScopeId: Optional[str] = None
    forceRealign: Optional[bool] = None
    alignmentPass: Optional[str] = None
    remediationReason: Optional[str] = None
    workflowNodeKey: Optional[str] = None
    stageFastqs: Optional[Literal["local"]] = Field(
        default=None,
        description=(
            "When 'local', copy the resolved FASTQ pair (trimmed when present) from "
            "/work into the worker-local BAM dir and align from there; freed by "
            "delete_bam / failed-task cleanup."
        ),
    )
    resolvedConfig: Optional[MethylGrapherWgbsStepConfig] = Field(
        default=None,
        description="Merged actionConfig.methylgrapher_wgbs (assets + tool pins).",
    )


class MethylGrapherWgbsExtractTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "MethylGrapherWgbsExtract"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: str
    project: Optional[str] = Field(
        default=None,
        description="Legacy alias of projectPath from older input templates (provenance only).",
    )
    executionScopeId: Optional[str] = None
    forceRealign: Optional[bool] = None
    workDirMode: Optional[Literal["local"]] = Field(
        default=None,
        description=(
            "When 'local', run MethylCall/MergeCpG and write H5/patterns/manifest in "
            "the worker-local extract dir, then publish only *.h5/*.json to sampleDir."
        ),
    )
    resolvedConfig: Optional[MethylGrapherWgbsStepConfig] = Field(
        default=None,
        description="Merged actionConfig.methylgrapher_wgbs (+ extract overlays).",
    )


class DemultiplexTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "SampleDemultiplex"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = Field(
        default=None,
        description="Legacy alias of projectPath from older input templates (provenance only).",
    )
    executionScopeId: Optional[str] = None
    barcodeTsv: Optional[str] = None
    skipDemultiplex: Optional[bool] = None
    resolvedConfig: Optional[dict] = Field(
        default=None,
        description="Merged demultiplex actionConfig (barcode_tsv, barcode_len, skip).",
    )


class DockerAlignTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "SampleDockerAlign"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = Field(
        default=None,
        description="Legacy alias of projectPath from older input templates (provenance only).",
    )
    executionScopeId: Optional[str] = None
    forceRealign: Optional[bool] = None
    alignmentPass: Optional[str] = None
    remediationReason: Optional[str] = None
    workflowNodeKey: Optional[str] = None
    stageFastqs: Optional[Literal["local"]] = Field(
        default=None,
        description=(
            "When 'local', copy the resolved FASTQ pair (trimmed when present) from "
            "/work into the worker-local BAM dir and align from there; freed by "
            "delete_bam / failed-task cleanup."
        ),
    )
    resolvedConfig: Optional[dict] = Field(
        default=None,
        description="Merged docker_align actionConfig (image, argv, gpu_flags).",
    )


class TrimFastqTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "SampleTrimFastq"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = Field(
        default=None,
        description="Study project path for provenance/logging only; not a config source.",
    )
    executionScopeId: Optional[str] = Field(
        default=None,
        description="Baked execution scope id from instance finalize (provenance).",
    )
    trimFront1: Optional[int] = None
    trimTail1: Optional[int] = None
    trimFront2: Optional[int] = None
    trimTail2: Optional[int] = None
    remediationReason: Optional[str] = None


class RemediationTrigger(BaseModel):
    """Why a QC re-evaluation was scheduled, bound by the program's realign branch."""

    model_config = ConfigDict(extra="forbid")

    disposition: Optional[str] = Field(
        default=None,
        description="Screening disposition that triggered remediation (e.g. REALIGN_TRIM).",
    )
    trimFront1: Optional[int] = Field(default=None, ge=0)
    trimTail1: Optional[int] = Field(default=None, ge=0)
    trimFront2: Optional[int] = Field(default=None, ge=0)
    trimTail2: Optional[int] = Field(default=None, ge=0)
    priorNode: Optional[str] = Field(
        default=None,
        description="Node key of the QC attempt that produced the disposition.",
    )


class MethylQcTaskInput(BaseModel):
    """sample.methyl_qc worker input. Picard tables are read from sampleDir;
    do not embed ExportedSampleQCV2Payload here."""

    model_config = ConfigDict(extra="forbid")

    tool: str = "MethylAlignmentQc"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = Field(
        default=None,
        description="Legacy alias of projectPath from older input templates (provenance only).",
    )
    executionScopeId: Optional[str] = None
    primaryAnalyte: Optional[str] = None
    alignmentMode: Optional[str] = Field(
        default=None,
        description=(
            "Science alignment mode from instance context "
            "(linear|pangenome|pangenome_wgbs). Required when sample dirs contain "
            "ambiguous metrics families; binds from ${var.alignmentMode}."
        ),
    )
    resolvedConfig: Optional[dict] = Field(
        default=None,
        description=(
            "Merged actionConfig.alignment_qc baked at instance configuration. "
            "This is the QC window; the handler must not replace it with site defaults."
        ),
    )
    sampleContext: Optional[dict] = Field(
        default=None,
        description=(
            "Foreach sample record. core_guardrails or actionConfig.alignment_qc "
            "on the sample overlay the instance resolvedConfig for this sample only."
        ),
    )
    alignmentPass: Optional[str] = None
    qcAttempt: Optional[int] = None
    qcAttemptReason: Optional[str] = None
    remediationTrigger: Optional[RemediationTrigger] = Field(
        default=None,
        description="Set on retry QC nodes so the attempt record keeps the trim provenance.",
    )
    workflowNodeKey: Optional[str] = None


class FragmentomicsTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "MethylFragmentomics"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = Field(
        default=None,
        description="Legacy alias of projectPath from older input templates (provenance only).",
    )
    executionScopeId: Optional[str] = None
    resolvedConfig: Optional[dict] = None


class MethylExtractTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "MethylExtract"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: str
    project: Optional[str] = Field(
        default=None,
        description="Legacy alias of projectPath from older input templates (provenance only).",
    )
    executionScopeId: Optional[str] = None
    resolvedConfig: Optional[dict] = Field(
        default=None,
        description="Merged actionConfig.methyl_extract baked at instance configuration.",
    )


class ExtractionQcTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "MethylExtractionQc"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = Field(
        default=None,
        description="Legacy alias of projectPath from older input templates (provenance only).",
    )
    executionScopeId: Optional[str] = None
    resolvedConfig: Optional[dict] = Field(
        default=None,
        description=(
            "Merged actionConfig.extraction_qc baked at instance configuration. "
            "This is the QC window; the handler must not replace it with site defaults."
        ),
    )
    sampleContext: Optional[dict] = Field(
        default=None,
        description=(
            "Foreach sample record. guardrails or actionConfig.extraction_qc "
            "on the sample overlay the instance resolvedConfig for this sample only."
        ),
    )


class DeleteFastqsTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "SampleDeleteFastqs"
    sampleId: CodedSampleId
    sampleDir: str
    sampleRoot: Optional[str] = Field(
        default=None,
        description=(
            "Sample identity root holding shared FASTQs. Delete targets this directory "
            "(not the align.* product leaf)."
        ),
    )
    projectPath: Optional[str] = Field(
        default=None,
        description="Study project path for provenance/logging only; not a config source.",
    )
    executionScopeId: Optional[str] = Field(
        default=None,
        description="Baked execution scope id from instance finalize (provenance).",
    )


class DeleteBamTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "SampleDeleteBam"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = Field(
        default=None,
        description="Study project path for provenance/logging only; not a config source.",
    )
    executionScopeId: Optional[str] = Field(
        default=None,
        description="Baked execution scope id from instance finalize (provenance).",
    )


class QcFailedTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "SampleMarkFailed"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = Field(
        default=None,
        description="Study project path for provenance/logging only; not a config source.",
    )
    executionScopeId: Optional[str] = Field(
        default=None,
        description="Baked execution scope id from instance finalize (provenance).",
    )
    reason: Optional[str] = None


SampleRejectReason = Literal[
    "qc_failed",
    "alignment_qc_failed",
    "alignment_qc_failed_after_retry",
    "extraction_qc_failed",
    "nanopore_align_qc_failed",
    "proteomics_qc_failed",
    "rna_qc_failed",
]


class ArchiveSampleTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "SampleArchive"
    sampleId: CodedSampleId
    sampleDir: str
    sampleRoot: Optional[str] = Field(
        default=None,
        description=("Sample identity root for shared FASTQs. BAM/H5/QC archive from sampleDir."),
    )
    sampleDestination: SampleDestinationLocation | None = None
    h5Destination: SampleDestinationLocation | None = None
    mode: str = "full"
    rejectReason: Optional[SampleRejectReason] = None
    alignmentQcPath: Optional[str] = None
    qcPath: Optional[str] = None
    projectPath: Optional[str] = None
    executionScopeId: Optional[str] = Field(
        default=None,
        description="Baked execution scope id from instance finalize (provenance).",
    )
    h5Files: Optional[List[str]] = None


class QcHistoryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt: int = 1
    reason: BoundedStr = ""
    overall_pass: Optional[bool] = None
    disposition: Optional[BoundedCode] = None


class ScreeningOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    disposition: Optional[BoundedCode] = None
    trim_front1: int = 0
    trim_tail1: int = 0
    trim_front2: int = 0
    trim_tail2: int = 0
    message: Optional[BoundedStr] = None


class GuardrailsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overall_pass: Optional[bool] = None
    screening: ScreeningOutput = Field(default_factory=ScreeningOutput)


class SampleIdOutput(ActionOutputBase):
    sampleId: Optional[BoundedStr] = None


class DownloadFastqTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedStr] = None
    fastqFiles: List[BoundedPath] = Field(default_factory=list)
    n_files: int = 0


class ParabricksTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedStr] = None
    bamPath: Optional[BoundedPath] = None
    metricsJson: Optional[BoundedPath] = None
    qcMetricsTar: Optional[BoundedPath] = None


class MethylGrapherWgbsAlignTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedStr] = None
    bamPath: Optional[BoundedPath] = None
    gafPath: Optional[BoundedPath] = None
    metricsJson: Optional[BoundedPath] = None
    qcMetricsTar: Optional[BoundedPath] = None
    dedupMetricsPath: Optional[BoundedPath] = None
    conversionReportPath: Optional[BoundedPath] = None


class DemultiplexTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedStr] = None
    fastqR1: Optional[BoundedPath] = None
    fastqR2: Optional[BoundedPath] = None
    n_reads_kept: Optional[int] = None
    barcode: Optional[BoundedCode] = None
    skipped: bool = False


class TrimFastqTaskOutput(ActionOutputBase):
    sampleId: CodedSampleId
    trimFront1: str = Field(default="0", pattern=r"^[0-9]{1,8}$")
    trimTail1: str = Field(default="0", pattern=r"^[0-9]{1,8}$")
    trimFront2: str = Field(default="0", pattern=r"^[0-9]{1,8}$")
    trimTail2: str = Field(default="0", pattern=r"^[0-9]{1,8}$")
    trimmedR1: str = Field(max_length=1024)
    trimmedR2: str = Field(max_length=1024)
    logReason: str = Field(default="", max_length=256)


class MethylQcTaskOutput(ActionOutputBase):
    """sample.methyl_qc worker output. ``qcPath`` points at the slim V2.1
    guardrail summary; this model is not ExportedSampleQCV2Payload."""

    sampleId: CodedSampleId
    qcPath: str = Field(max_length=1024)
    guardrails: GuardrailsOutput
    screening: ScreeningOutput
    qcHistory: List[QcHistoryEntry] = Field(default_factory=list)
    remediateAlignment: bool = False
    remediateR2Trim: bool = False


class FragmentomicsTaskOutput(ActionOutputBase):
    sampleId: CodedSampleId
    outputDir: str = Field(max_length=1024)
    n_fragments: Optional[int] = None
    summary_path: Optional[BoundedPath] = None


class MarkFailedTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedStr] = None
    sampleDir: Optional[BoundedPath] = None
    status: Literal["QC_FAILED"] = Field(default="QC_FAILED", pattern=r"^QC_FAILED$")
    reason: str = Field(default="alignment_qc_failed", max_length=256)


class DeleteTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedStr] = None
    deleted: bool = True
    n_files_removed: int = 0


class ExtractionQcTaskOutput(ActionOutputBase):
    sampleId: CodedSampleId
    qcPath: str = Field(max_length=1024)
    guardrails: GuardrailsOutput
    extraction_pass: Optional[bool] = None


class ArchiveSampleTaskOutput(ActionOutputBase):
    sampleId: CodedSampleId
    archiveMode: Literal["full", "qc_only", "none"] = "full"
    rejectReason: Optional[SampleRejectReason] = None
    uploadedFiles: List[BoundedPath] = Field(default_factory=list)
    skippedFiles: List[BoundedPath] = Field(default_factory=list)
    remotePrefix: str = Field(default="", max_length=1024)
    uploadedCount: int = 0
    skippedCount: int = 0
    sampleArchived: bool = False
    archiveSkipped: bool = False
    skipReason: Optional[BoundedCode] = None
    missingConfiguration: List[BoundedStr] = Field(default_factory=list)
    archiveManifestPath: Optional[BoundedPath] = None


class MethylExtractTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedStr] = None
    h5Files: List[BoundedPath] = Field(default_factory=list)
    n_h5_files: int = 0
