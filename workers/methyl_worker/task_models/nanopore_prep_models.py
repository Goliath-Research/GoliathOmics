"""Strict Pydantic models for Nanopore sample-prep workflow actions.

All new output models obey W17 / G5 closed output schema policy:
every nested object sets ``extra="forbid"`` and every string property / list
element bounds length or constrains via ``Literal``.
"""

from __future__ import annotations

from typing import Annotated, Dict, List, Literal, Optional

from methyl_domain.fastq_storage import FastqSourceLocation
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .base import ActionOutputBase

BoundedCode = Annotated[str, Field(max_length=64)]
BoundedStr = Annotated[str, Field(max_length=256)]
BoundedPath = Annotated[str, Field(max_length=4096)]


class DownloadNanoporeReadsTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "SampleDownloadNanoporeReads"
    sampleId: str
    sampleDir: str
    sampleRoot: Optional[str] = None
    nanoporeSource: Optional[FastqSourceLocation] = None
    fastqSource: Optional[FastqSourceLocation] = None
    projectPath: Optional[str] = None
    executionScopeId: Optional[str] = None
    resolvedConfig: Optional[dict] = None

    @model_validator(mode="after")
    def _require_source(self) -> "DownloadNanoporeReadsTaskInput":
        if self.nanoporeSource is None and self.fastqSource is None:
            raise ValueError("DownloadNanoporeReadsTaskInput requires nanoporeSource or fastqSource")
        return self


class DownloadNanoporeReadsTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedCode] = None
    sampleDir: Optional[BoundedPath] = None
    downloadedFiles: List[BoundedPath] = Field(default_factory=list)
    n_files: int = 0
    inputKind: Literal["ubam", "modbam", "pod5", "fastq", "mixed"] = "ubam"


class NanoporeBasecallTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "SampleNanoporeBasecall"
    sampleId: str
    sampleDir: str
    sampleRoot: Optional[str] = None
    projectPath: Optional[str] = None
    project: Optional[str] = None
    executionScopeId: Optional[str] = None
    workflowNodeKey: Optional[str] = None
    resolvedConfig: Optional[dict] = None


class NanoporeBasecallTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedCode] = None
    ubamPath: Optional[BoundedPath] = None
    engine: Optional[BoundedCode] = None
    n_reads_basecalled: Optional[int] = None


class GoliathLongReadAlignTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "GoliathLongReadAlign"
    sampleId: str
    sampleDir: str
    sampleRoot: Optional[str] = None
    projectPath: Optional[str] = None
    project: Optional[str] = None
    referenceFasta: Optional[str] = None
    siteConfigPath: Optional[str] = None
    executionScopeId: Optional[str] = None
    workflowNodeKey: Optional[str] = None
    resolvedConfig: Optional[dict] = None


class GoliathLongReadAlignTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedCode] = None
    bamPath: Optional[BoundedPath] = None
    baiPath: Optional[BoundedPath] = None
    metricsJson: Optional[BoundedPath] = None
    device: Optional[Literal["auto", "nvidia", "amd", "cpu"]] = None
    mapper: Optional[Literal["mojo", "minimap2", "auto"]] = None
    modTagsPreserved: bool = True
    n_reads_total: Optional[int] = None
    n_reads_mapped: Optional[int] = None


class ValidateModBamTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "SampleValidateModBam"
    sampleId: str
    sampleDir: str
    sampleRoot: Optional[str] = None
    projectPath: Optional[str] = None
    project: Optional[str] = None
    executionScopeId: Optional[str] = None
    workflowNodeKey: Optional[str] = None
    resolvedConfig: Optional[dict] = None


class ValidateModBamTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedCode] = None
    bamPath: Optional[BoundedPath] = None
    baiPath: Optional[BoundedPath] = None
    metricsJson: Optional[BoundedPath] = None
    coordinateSorted: bool = True
    indexed: bool = True
    modTagsPresent: bool = True
    modCodesFound: List[BoundedCode] = Field(default_factory=list)


class NanoporeGuardrailsOutput(BaseModel):
    """W17/G5-closed guardrails summary for Nanopore single-end linear BAM QC."""

    model_config = ConfigDict(extra="forbid")

    overall_pass: bool
    metrics_family: Literal["nanopore_linear"] = "nanopore_linear"
    failed_metrics: List[BoundedCode] = Field(default_factory=list)
    mapping_rate: Optional[float] = None
    read_length_n50: Optional[int] = None
    median_qscore: Optional[float] = None
    chimeric_rate: Optional[float] = None
    mean_depth: Optional[float] = None
    mod_tags_present: Optional[bool] = None


class NanoporeAlignQcTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "NanoporeAlignQc"
    sampleId: str
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = None
    executionScopeId: Optional[str] = None
    workflowNodeKey: Optional[str] = None
    sampleContext: Optional[Dict[str, object]] = None
    resolvedConfig: Optional[dict] = None


class NanoporeAlignQcTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedCode] = None
    qcPath: Optional[BoundedPath] = None
    guardrails: Optional[NanoporeGuardrailsOutput] = None
    nanoporeQcPass: Optional[bool] = None
    modCodesFound: List[BoundedCode] = Field(default_factory=list)


class GoliathModExtractTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "GoliathModExtract"
    sampleId: str
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = None
    referenceFasta: Optional[str] = None
    siteConfigPath: Optional[str] = None
    executionScopeId: Optional[str] = None
    workflowNodeKey: Optional[str] = None
    resolvedConfig: Optional[dict] = None


class GoliathModExtractTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedCode] = None
    h5Files: List[BoundedPath] = Field(default_factory=list)
    n_h5_files: int = 0
    contextsExtracted: List[Literal["m6A", "m4C", "5mC", "5hmC"]] = Field(default_factory=list)
    extractionManifestPath: Optional[BoundedPath] = None


class GoliathMotifProfileTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "MojoMotifProfile"
    sampleId: str
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = None
    referenceFasta: Optional[str] = None
    siteConfigPath: Optional[str] = None
    executionScopeId: Optional[str] = None
    workflowNodeKey: Optional[str] = None
    resolvedConfig: Optional[dict] = None


class GoliathMotifProfileTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedCode] = None
    motifsH5Path: Optional[BoundedPath] = None
    summaryJsonPath: Optional[BoundedPath] = None
    n_motifs_discovered: int = 0
    n_known_motifs_evaluated: int = 0
    device: Optional[Literal["auto", "nvidia", "amd", "cpu"]] = None


class DeleteNanoporeReadsTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "SampleDeleteNanoporeReads"
    sampleId: Optional[str] = None
    sampleDir: str
    sampleRoot: Optional[str] = None
    keepPod5: bool = False


class DeleteNanoporeReadsTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedCode] = None
    deleted: bool = False
    n_files_removed: int = 0
