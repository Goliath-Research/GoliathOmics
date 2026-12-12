"""
Tagged domain value types stored in wf.scope_variable as JSON objects.

Every model includes a literal ``$type`` field for discrimination.
"""

from __future__ import annotations

from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .fastq_storage import FastqSourceLocation

BoundedCode = Annotated[str, Field(max_length=64)]
BoundedStr = Annotated[str, Field(max_length=256)]
BoundedPath = Annotated[str, Field(max_length=4096)]

DomainTypeName = Literal[
    "MethylIngestRef",
    "MethylSampleRef",
    "AlignmentQcRef",
    "ExtractionQcRef",
    "FragmentomicsRef",
    "MethylationMatrixRef",
    "MethylGroup",
    "MethylCentroidRef",
    "MethylDetectionRef",
    "StratifiedCohortDraw",
    "CentroidSeedGroup",
    "ComparisonSpec",
    "ResolvedComparison",
    "ResolvedProject",
]

DOMAIN_TYPE_NAMES: tuple[str, ...] = (
    "MethylIngestRef",
    "MethylSampleRef",
    "AlignmentQcRef",
    "ExtractionQcRef",
    "FragmentomicsRef",
    "MethylationMatrixRef",
    "MethylGroup",
    "MethylCentroidRef",
    "MethylDetectionRef",
    "StratifiedCohortDraw",
    "CentroidSeedGroup",
    "ComparisonSpec",
    "ResolvedComparison",
    "ResolvedProject",
)


def domain_type_names() -> List[str]:
    return list(DOMAIN_TYPE_NAMES)


class DomainTaggedModel(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class ClosedDomainTaggedModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class QcScreeningSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    disposition: Optional[BoundedCode] = None
    trim_front1: int = 0
    trim_tail1: int = 0
    trim_front2: int = 0
    trim_tail2: int = 0
    message: Optional[BoundedStr] = None


class QcHistorySummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt: int = 1
    reason: BoundedStr = ""
    overall_pass: Optional[bool] = None
    disposition: Optional[BoundedCode] = None


class QcGuardrailsSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overall_pass: Optional[bool] = None
    screening: Optional[QcScreeningSummary] = None
    qc_history: Optional[List[QcHistorySummary]] = None


class SampleArchiveSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    remotePrefix: Optional[BoundedPath] = None
    uploadedFiles: List[BoundedPath] = Field(default_factory=list)
    skippedFiles: List[BoundedPath] = Field(default_factory=list)
    archiveMode: Optional[Literal["full", "qc_only", "none"]] = None
    sampleArchived: Optional[bool] = None
    archiveSkipped: Optional[bool] = None
    skipReason: Optional[BoundedCode] = None
    missingConfiguration: List[BoundedStr] = Field(default_factory=list)


class CentroidOverrideEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: BoundedStr
    centroidDir: BoundedPath


class MethylIngestRef(DomainTaggedModel):
    """Pre-download sample ingest descriptor (structured source known, files not yet local)."""

    type: Literal["MethylIngestRef"] = Field(alias="$type", default="MethylIngestRef")
    sampleId: BoundedStr
    sampleDir: Optional[BoundedPath] = None
    fastqSource: Optional[FastqSourceLocation] = None
    fastqUris: Optional[List[BoundedPath]] = None
    fileCount: Optional[int] = None


class AlignmentQcRef(ClosedDomainTaggedModel):
    """Alignment QC JSON artifact and pass/fail gate."""

    type: Literal["AlignmentQcRef"] = Field(alias="$type", default="AlignmentQcRef")
    qcPath: BoundedPath
    overallPass: bool
    guardrails: Optional[QcGuardrailsSummary] = None


class ExtractionQcRef(ClosedDomainTaggedModel):
    """Post-extraction QC JSON artifact and pass/fail gate."""

    type: Literal["ExtractionQcRef"] = Field(alias="$type", default="ExtractionQcRef")
    qcPath: BoundedPath
    overallPass: bool
    guardrails: Optional[QcGuardrailsSummary] = None


class FragmentomicsRef(ClosedDomainTaggedModel):
    """cfDNA fragmentomics run artifacts."""

    type: Literal["FragmentomicsRef"] = Field(alias="$type", default="FragmentomicsRef")
    outputDir: BoundedPath
    summaryPath: Optional[BoundedPath] = None


class MethylationMatrixRef(ClosedDomainTaggedModel):
    """Post-extract per-chromosome HDF5 methylation matrices on disk."""

    type: Literal["MethylationMatrixRef"] = Field(
        alias="$type", default="MethylationMatrixRef"
    )
    sampleDir: BoundedPath
    chromosomes: List[BoundedCode] = Field(default_factory=list)
    contexts: List[BoundedCode] = Field(default_factory=lambda: ["CG"])
    h5Pattern: BoundedStr = "{chr}-{ctx}.h5"
    h5Files: Optional[List[BoundedPath]] = None


class MethylSampleRef(ClosedDomainTaggedModel):
    """Sample lifecycle handle; fields accumulate through sample prep."""

    type: Literal["MethylSampleRef"] = Field(alias="$type", default="MethylSampleRef")
    sampleId: BoundedStr
    sampleDir: BoundedPath
    fastqFiles: Optional[List[BoundedPath]] = None
    bamPath: Optional[BoundedPath] = None
    metricsJson: Optional[BoundedPath] = None
    alignmentQc: Optional[AlignmentQcRef] = None
    extractionQc: Optional[ExtractionQcRef] = None
    fragmentomics: Optional[FragmentomicsRef] = None
    methylation: Optional[MethylationMatrixRef] = None
    h5Archive: Optional[SampleArchiveSummary] = None
    status: Optional[BoundedCode] = None


class MethylGroupSampleRef(ClosedDomainTaggedModel):
    """Shallow sample handle for planned cohort draws (keeps action schemas within G5 depth cap)."""

    type: Literal["MethylSampleRef"] = Field(alias="$type", default="MethylSampleRef")
    sampleId: BoundedStr
    sampleDir: BoundedPath
    status: Optional[BoundedCode] = None


class MethylGroup(ClosedDomainTaggedModel):
    """Cohort of samples (static project group or MC train/val draw)."""

    type: Literal["MethylGroup"] = Field(alias="$type", default="MethylGroup")
    label: BoundedStr
    role: Optional[Literal["control", "disease", "stage", "other"]] = None
    sampleRefs: Optional[List[MethylSampleRef]] = None
    sampleCsv: Optional[BoundedPath] = None
    trainCsv: Optional[BoundedPath] = None
    testCsv: Optional[BoundedPath] = None
    valCsv: Optional[BoundedPath] = None
    count: Optional[int] = None
    projectPath: Optional[BoundedPath] = None


class PlannedMethylGroup(ClosedDomainTaggedModel):
    """Cohort group inside ValidationPlannedIteration with shallow sample refs (G5 depth <= 16)."""

    type: Literal["MethylGroup"] = Field(alias="$type", default="MethylGroup")
    label: BoundedStr
    role: Optional[Literal["control", "disease", "stage", "other"]] = None
    sampleRefs: Optional[List[MethylGroupSampleRef]] = None
    sampleCsv: Optional[BoundedPath] = None
    trainCsv: Optional[BoundedPath] = None
    testCsv: Optional[BoundedPath] = None
    valCsv: Optional[BoundedPath] = None
    count: Optional[int] = None
    projectPath: Optional[BoundedPath] = None

    @classmethod
    def from_methyl_group(cls, value: Any) -> Any:
        if isinstance(value, MethylGroup):
            refs = (
                [
                    {
                        "$type": "MethylSampleRef",
                        "sampleId": r.sampleId,
                        "sampleDir": r.sampleDir,
                        "status": r.status,
                    }
                    for r in value.sampleRefs
                ]
                if value.sampleRefs is not None
                else None
            )
            return {
                "$type": "MethylGroup",
                "label": value.label,
                "role": value.role,
                "sampleRefs": refs,
                "sampleCsv": value.sampleCsv,
                "trainCsv": value.trainCsv,
                "testCsv": value.testCsv,
                "valCsv": value.valCsv,
                "count": value.count,
                "projectPath": value.projectPath,
            }
        return value


class MethylCentroidRef(DomainTaggedModel):
    """Centroid HDF5 artifact for one group × chromosome × context."""

    type: Literal["MethylCentroidRef"] = Field(alias="$type", default="MethylCentroidRef")
    groupLabel: BoundedStr
    outputDir: BoundedPath
    chromosome: BoundedCode
    context: BoundedCode = "CG"
    h5Path: Optional[BoundedPath] = None


class ComparisonSpecRef(ClosedDomainTaggedModel):
    """Pairwise control vs disease comparison."""

    type: Literal["ComparisonSpec"] = Field(alias="$type", default="ComparisonSpec")
    controlGroup: BoundedStr
    diseaseGroup: BoundedStr
    comparisonLabel: Optional[BoundedStr] = None


class McIterationTaskConfig(BaseModel):
    """Structured MC iteration taskConfig embedded in StratifiedCohortDraw / planner output."""

    model_config = ConfigDict(extra="forbid")

    runId: BoundedStr
    phase: BoundedCode
    iteration: int = Field(..., ge=0)
    layout: BoundedCode
    trainFraction: float = Field(..., gt=0.0, lt=1.0)
    seed: Optional[int] = None
    projectJson: BoundedPath
    runDir: BoundedPath
    monteCarloRunsRoot: BoundedPath
    detectorStepOverride: Optional[BoundedPath] = None
    testControlCsv: Optional[BoundedPath] = None
    testDiseaseCsv: Optional[BoundedPath] = None
    testGroupsJson: Optional[BoundedPath] = None
    valControlCsv: Optional[BoundedPath] = None
    valDiseaseCsv: Optional[BoundedPath] = None
    valGroupsJson: Optional[BoundedPath] = None
    centroidGroup1Override: Optional[BoundedPath] = None
    centroidGroup2Override: Optional[BoundedPath] = None
    centroidOverridesByLabel: Optional[List[CentroidOverrideEntry]] = None

    @model_validator(mode="before")
    @classmethod
    def _coerce_centroid_overrides(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("centroidOverridesByLabel"), dict):
            raw_map = data["centroidOverridesByLabel"]
            data = {
                **data,
                "centroidOverridesByLabel": [
                    {"label": str(k), "centroidDir": str(v)}
                    for k, v in raw_map.items()
                ],
            }
        return data


class CentroidGroupScope(BaseModel):
    """Per-group centroid wire payload for one MC iteration (workflow FOREACH item)."""

    model_config = ConfigDict(extra="forbid")

    label: BoundedStr
    addSamples: List[BoundedPath] = Field(default_factory=list)
    removeSamples: List[BoundedPath] = Field(default_factory=list)
    centroidDir: BoundedPath
    centroidSeedDir: Optional[BoundedPath] = None


class CentroidSeedGroup(ClosedDomainTaggedModel):
    """Shared per-cohort centroid seed built before parallel MC iterations."""

    type: Literal["CentroidSeedGroup"] = Field(alias="$type", default="CentroidSeedGroup")
    label: BoundedStr
    addSamples: List[BoundedPath] = Field(default_factory=list)
    removeSamples: List[BoundedPath] = Field(default_factory=list)
    centroidDir: BoundedPath


class MethylDetectionRef(DomainTaggedModel):
    """Scope-facing detector run summary (paths, not full DMP table)."""

    type: Literal["MethylDetectionRef"] = Field(alias="$type", default="MethylDetectionRef")
    comparisonLabel: str
    controlGroup: str
    diseaseGroup: str
    nDmps: Optional[int] = None
    dmpCsvPath: Optional[str] = None
    outputDir: Optional[str] = None
    chromosome: Optional[str] = None
    context: Optional[str] = None


class StratifiedCohortDraw(DomainTaggedModel):
    """One Monte Carlo stratified subsample draw with train/val groups."""

    type: Literal["StratifiedCohortDraw"] = Field(
        alias="$type", default="StratifiedCohortDraw"
    )
    runId: str
    phase: str
    seed: Optional[int] = None
    trainFraction: Optional[float] = None
    projectPath: str
    groups: List[MethylGroup] = Field(default_factory=list)
    comparisons: List[ComparisonSpecRef] = Field(default_factory=list)
    taskConfig: Optional[McIterationTaskConfig] = None


class ResolvedComparison(DomainTaggedModel):
    """Fully materialized comparison with artifact dirs and per-side sample paths."""

    type: Literal["ResolvedComparison"] = Field(alias="$type", default="ResolvedComparison")
    label: str = Field(description="Comparison label (usually disease group name).")
    controlGroup: str
    diseaseGroup: str
    comparisonLabel: Optional[str] = None
    centroid1Dir: str = Field(description="Control-side centroid output directory.")
    centroid2Dir: str = Field(description="Disease-side centroid output directory.")
    detectOutDir: str = Field(description="Detection output directory for this comparison.")
    mapperOutDir: str = Field(description="Mapper output directory for this comparison.")
    enricherOutDir: str = Field(description="Enricher output directory for this comparison.")
    classifierOutDir: Optional[str] = Field(
        default=None,
        description="Classifier output directory when configured for this comparison.",
    )
    controlSamplePaths: List[str] = Field(
        default_factory=list,
        description="Absolute HDF5/sample paths for the control side.",
    )
    diseaseSamplePaths: List[str] = Field(
        default_factory=list,
        description="Absolute HDF5/sample paths for the disease side.",
    )


class ResolvedProject(DomainTaggedModel):
    """Study manifest materialized for worker actions (paths + cohorts, no re-read of /work)."""

    type: Literal["ResolvedProject"] = Field(alias="$type", default="ResolvedProject")
    projectPath: str = Field(description="Provenance path to study manifest (logging only on worker path).")
    groups: List[MethylGroup] = Field(default_factory=list)
    comparisons: List[ResolvedComparison] = Field(default_factory=list)
    chromosomes: List[str] = Field(default_factory=list)
    contexts: List[str] = Field(default_factory=lambda: ["CG"])
    centroid1Dir: Optional[str] = Field(
        default=None,
        description="Shared control centroid dir for the primary comparison when applicable.",
    )
    centroidSeedGroups: Optional[List[CentroidSeedGroup]] = Field(
        default=None,
        description="Optional MC seed centroid groups when monteCarloRunsRoot is resolved.",
    )


DOMAIN_MODEL_BY_TYPE: Dict[str, type[DomainTaggedModel]] = {
    "MethylIngestRef": MethylIngestRef,
    "MethylSampleRef": MethylSampleRef,
    "AlignmentQcRef": AlignmentQcRef,
    "ExtractionQcRef": ExtractionQcRef,
    "FragmentomicsRef": FragmentomicsRef,
    "MethylationMatrixRef": MethylationMatrixRef,
    "MethylGroup": MethylGroup,
    "MethylCentroidRef": MethylCentroidRef,
    "MethylDetectionRef": MethylDetectionRef,
    "StratifiedCohortDraw": StratifiedCohortDraw,
    "CentroidSeedGroup": CentroidSeedGroup,
    "ComparisonSpec": ComparisonSpecRef,
    "ResolvedComparison": ResolvedComparison,
    "ResolvedProject": ResolvedProject,
}


def parse_domain_value(data: Dict[str, Any]) -> DomainTaggedModel:
    """Validate a tagged JSON object against its domain schema."""
    type_name = data.get("$type") or data.get("type")
    if not type_name or type_name not in DOMAIN_MODEL_BY_TYPE:
        raise ValueError(f"unknown domain $type: {type_name!r}")
    return DOMAIN_MODEL_BY_TYPE[type_name].model_validate(data)


def to_tagged_json(model: DomainTaggedModel) -> Dict[str, Any]:
    """Serialize with ``$type`` key for engine scope storage."""
    payload = model.model_dump(mode="json", by_alias=True, exclude_none=True)
    if "$type" not in payload and "type" in payload:
        payload["$type"] = payload.pop("type")
    return payload
