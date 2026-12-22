"""Strict Pydantic I/O models for pipeline workflow actions."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .base import ActionOutputBase, BoundedCode, BoundedPath, BoundedStr
from .step_override_models import (
    CentroidStepOverride,
    ClassifierStepOverride,
    DmpSelectStepOverride,
    DetectorStepOverride,
    EnricherStepOverride,
    MapperStepOverride,
    PredictorStepOverride,
    ProgressionStepOverride,
)


class CentroidTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    project: Optional[str] = None
    projectPath: Optional[str] = None
    group: Optional[str] = None
    chromosome: Optional[str] = None
    context: Optional[str] = None
    comparison: Optional[str] = None
    outputDir: Optional[str] = None
    centroid1Dir: Optional[str] = None
    centroid2Dir: Optional[str] = None
    centroidSeedDir: Optional[str] = None
    addSamples: Optional[List[str]] = None
    removeSamples: Optional[List[str]] = None
    residualizeCoefDir: Optional[str] = Field(
        default=None,
        description="Optional residualize_fit coefficient directory. Absent = raw betas.",
    )
    stepOverride: Optional[CentroidStepOverride] = None


class CentroidTaskOutput(ActionOutputBase):
    group: Optional[BoundedStr] = None
    chromosome: Optional[BoundedCode] = None
    context: Optional[BoundedCode] = None
    output_dir: Optional[BoundedPath] = None
    centroid_h5_path: Optional[BoundedPath] = None
    n_samples: Optional[int] = None
    n_positions: Optional[int] = None


class DetectorTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    project: Optional[str] = None
    projectPath: Optional[str] = None
    group: Optional[str] = None
    chromosome: Optional[str] = None
    context: Optional[str] = None
    comparison: Optional[str] = None
    outputDir: Optional[str] = None
    centroid1Dir: Optional[str] = None
    centroid2Dir: Optional[str] = None
    stepOverride: Optional[DetectorStepOverride] = None
    fixedDmpPanel: Optional[str] = None


class DetectorTaskOutput(ActionOutputBase):
    group: Optional[BoundedStr] = None
    chromosome: Optional[BoundedCode] = None
    context: Optional[BoundedCode] = None
    output_dir: Optional[BoundedPath] = None
    n_statistical_dmps: Optional[int] = None
    n_biological_dmps: Optional[int] = None
    discovery_csv: Optional[BoundedPath] = None
    result_json_path: Optional[BoundedPath] = None


class MapperTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    project: Optional[str] = None
    projectPath: Optional[str] = None
    group: Optional[str] = None
    stepOverride: Optional[MapperStepOverride] = None


class MapperTaskOutput(ActionOutputBase):
    group: Optional[BoundedStr] = None
    chromosome: Optional[BoundedCode] = None
    context: Optional[BoundedCode] = None
    output_dir: Optional[BoundedPath] = None
    n_input_dmps: Optional[int] = None
    n_output_genes: Optional[int] = None
    output_csv: Optional[BoundedPath] = None
    output_json: Optional[BoundedPath] = None


class DerivedMeasuresTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    project: Optional[str] = None
    projectPath: Optional[str] = None
    outputDir: Optional[str] = None
    stepOverride: Optional[Dict[str, Any]] = None


class DerivedMeasuresTaskOutput(ActionOutputBase):
    output_dir: Optional[BoundedPath] = None
    output_csv: Optional[BoundedPath] = None
    n_samples: Optional[int] = None
    n_columns: Optional[int] = None


class CellDeconvolutionTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    project: Optional[str] = None
    projectPath: Optional[str] = None
    outputDir: Optional[str] = None
    stepOverride: Optional[Dict[str, Any]] = None


class CellDeconvolutionTaskOutput(ActionOutputBase):
    output_dir: Optional[BoundedPath] = None
    output_csv: Optional[BoundedPath] = None
    n_samples: Optional[int] = None
    n_columns: Optional[int] = None
    n_ok: Optional[int] = None


class ResidualizeFitTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    project: Optional[str] = None
    projectPath: Optional[str] = None
    outputDir: Optional[str] = None
    stepOverride: Optional[Dict[str, Any]] = None


class ResidualizeFitTaskOutput(ActionOutputBase):
    output_dir: Optional[BoundedPath] = None
    n_files: Optional[int] = None
    n_train_samples: Optional[int] = None
    manifest_path: Optional[BoundedPath] = None


class ConfounderScoresTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    project: Optional[str] = None
    projectPath: Optional[str] = None
    outputDir: Optional[str] = None
    stepOverride: Optional[Dict[str, Any]] = None


class ConfounderScoresTaskOutput(ActionOutputBase):
    output_dir: Optional[BoundedPath] = None
    output_csv: Optional[BoundedPath] = None
    n_samples: Optional[int] = None
    n_columns: Optional[int] = None


class InfoMeasuresTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    project: Optional[str] = None
    projectPath: Optional[str] = None
    outputDir: Optional[str] = None
    stepOverride: Optional[Dict[str, Any]] = None


class InfoMeasuresTaskOutput(ActionOutputBase):
    output_dir: Optional[BoundedPath] = None
    output_csv: Optional[BoundedPath] = None
    confirmation_report: Optional[BoundedPath] = None
    n_samples: Optional[int] = None
    n_columns: Optional[int] = None
    n_jsd_windows: Optional[int] = None
    status: Optional[BoundedCode] = None


class MhbMhlTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    project: Optional[str] = None
    projectPath: Optional[str] = None
    outputDir: Optional[str] = None
    stepOverride: Optional[Dict[str, Any]] = None


class MhbMhlTaskOutput(ActionOutputBase):
    output_dir: Optional[BoundedPath] = None
    mhl_matrix: Optional[BoundedPath] = None
    mhb_bed: Optional[BoundedPath] = None
    mhb_qc: Optional[BoundedPath] = None
    n_samples: Optional[int] = None
    n_blocks: Optional[int] = None
    status: Optional[BoundedCode] = None


class EnricherTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    project: Optional[str] = None
    projectPath: Optional[str] = None
    comparison: Optional[str] = None
    outputDir: Optional[str] = None
    stepOverride: Optional[EnricherStepOverride] = None


class EnricherTaskOutput(ActionOutputBase):
    comparison: Optional[BoundedStr] = None
    output_dir: Optional[BoundedPath] = None
    all_complete: Optional[bool] = None
    completeness_manifest_path: Optional[BoundedPath] = None
    n_comparisons: Optional[int] = None


class ProgressionTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    project: Optional[str] = None
    projectPath: Optional[str] = None
    orderedComparisonLabels: Optional[List[str]] = None
    outputDir: Optional[str] = None
    stepOverride: Optional[ProgressionStepOverride] = None


class ProgressionTaskOutput(ActionOutputBase):
    output_dir: Optional[BoundedPath] = None
    n_comparisons: Optional[int] = None
    summary_path: Optional[BoundedPath] = None


class ClassifierTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    project: Optional[str] = None
    projectPath: Optional[str] = None
    group: Optional[str] = None
    outputDir: Optional[str] = None
    stepOverride: Optional[ClassifierStepOverride] = None
    fixedDmpPanel: Optional[str] = None
    residualizeCoefDir: Optional[str] = Field(
        default=None,
        description=(
            "Optional residualize_fit coefficient directory. Null/absent = raw betas "
            "(shipped path). Bind when scoring residualized centroids."
        ),
    )


class ClassifierTaskOutput(ActionOutputBase):
    output_dir: Optional[BoundedPath] = None
    model_path: Optional[BoundedPath] = None
    n_features: Optional[int] = None


class PredictorTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    project: Optional[str] = None
    projectPath: Optional[str] = None
    group: Optional[str] = None
    outputDir: Optional[str] = None
    stepOverride: Optional[PredictorStepOverride] = None
    residualizeCoefDir: Optional[str] = Field(
        default=None,
        description=(
            "Optional residualize_fit coefficient directory. Null/absent = raw betas "
            "(shipped path). Bind when scoring residualized centroids."
        ),
    )


class PredictorTaskOutput(ActionOutputBase):
    output_dir: Optional[BoundedPath] = None
    validation_metrics_path: Optional[BoundedPath] = None
    balanced_accuracy: Optional[float] = None


class DmpSelectTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "MethylDmpSelect"
    projectPath: Optional[str] = None
    project: Optional[str] = None
    group: Optional[str] = None
    chromosome: str
    context: Optional[Union[str, List[str]]] = None
    comparison: Optional[str] = None
    discoveryCsv: Optional[str] = None
    outputDir: Optional[str] = None
    stepOverride: Optional[DmpSelectStepOverride] = None

    @model_validator(mode="after")
    def _project_required(self) -> "DmpSelectTaskInput":
        if not (self.projectPath or self.project):
            raise ValueError("projectPath or project is required")
        return self


class DmpSelectTaskOutput(ActionOutputBase):
    chromosome: Optional[BoundedCode] = None
    n_dmps_discovery: Optional[int] = None
    n_dmps_classifier: Optional[int] = None
    n_dmps_extended: Optional[int] = None
    discovery_csv: Optional[BoundedPath] = None
    classifier_csv: Optional[BoundedPath] = None
    extended_csv: Optional[BoundedPath] = None
    audit_path: Optional[BoundedPath] = None


class GeneSelectTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "MethylGeneSelect"
    projectPath: Optional[str] = None
    project: Optional[str] = None
    runDir: Optional[str] = None
    comparison: Optional[str] = None
    biomarkerFilter: bool = False

    @model_validator(mode="after")
    def _project_and_run_dir(self) -> "GeneSelectTaskInput":
        if not (self.projectPath or self.project):
            raise ValueError("projectPath or project is required")
        if not self.runDir:
            project = self.projectPath or self.project
            project_path = Path(str(project))
            self.runDir = str(project_path.parent if project_path.suffix else project_path)
        return self


class GeneSelectTaskOutput(ActionOutputBase):
    run_dir: Optional[BoundedPath] = None
    selected_k: Optional[int] = None
    balanced_accuracy: Optional[float] = None
    genes_classifier_csv: Optional[BoundedPath] = None
    gene_dmp_loci_csv: Optional[BoundedPath] = None
    metrics_json: Optional[BoundedPath] = None


class GeneFeatureSelectTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "MethylGeneFeatureSelect"
    mapperDir: str
    outputDir: str


class GeneFeatureSelectTaskOutput(ActionOutputBase):
    n_features: Optional[int] = None
    output_csv: Optional[BoundedPath] = None
    audit_path: Optional[BoundedPath] = None


class BiomarkerFilterSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    mode: Optional[BoundedCode] = None
    region_hits: List[BoundedStr] = Field(default_factory=list)
    biomarker_pool_size: Optional[int] = None
    n_genes_in_mapper_after_intersect: Optional[int] = None
    n_mapper_genes_input: Optional[int] = None
    n_after_csv_filters: Optional[int] = None
    n_after_region_hits: Optional[int] = None
    n_after_top_genes_cap: Optional[int] = None
    ppi_fetch_attempted: Optional[bool] = None
    ppi_cache_path: Optional[BoundedPath] = None
    ppi_score_threshold: Optional[float] = None
    n_string_edges: Optional[int] = None
    n_ppi_hubs: Optional[int] = None
    ppi_skip_reason: Optional[BoundedCode] = None
    empty_reason: Optional[BoundedCode] = None


class BiomarkerFilterTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "ValidationBiomarkerFilter"
    projectPath: Optional[str] = None
    project: Optional[str] = None
    runDir: Optional[str] = None

    @model_validator(mode="after")
    def _project_required(self) -> "BiomarkerFilterTaskInput":
        if not (self.projectPath or self.project):
            raise ValueError("projectPath or project is required")
        return self


class BacterialMotifCompareTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "BacterialMotifCompare"
    project: Optional[str] = None
    projectPath: Optional[str] = None
    comparison: Optional[str] = None
    outputDir: Optional[str] = None
    resolvedConfigPath: Optional[str] = None
    stepOverride: Optional[Dict[str, Any]] = None


class BacterialMotifCompareTaskOutput(ActionOutputBase):
    comparison: Optional[Annotated[str, Field(max_length=256)]] = None
    control_label: Optional[Annotated[str, Field(max_length=128)]] = None
    disease_label: Optional[Annotated[str, Field(max_length=128)]] = None
    n_control: int = 0
    n_disease: int = 0
    n_motifs_compared: int = 0
    n_differential_motifs: int = 0
    n_phasevarion_motifs: int = 0
    n_gain_motifs: int = 0
    n_loss_motifs: int = 0
    cross_strain_mode: bool = False
    balanced_accuracy: Optional[float] = None
    motif_compare_csv: Optional[Annotated[str, Field(max_length=4096)]] = None
    results_json: Optional[Annotated[str, Field(max_length=4096)]] = None
    feature_mode: Literal["bacterial_motif"] = Field(default="bacterial_motif", max_length=32)


class BacterialNaturalEnvelopeTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "BacterialNaturalEnvelope"
    project: Optional[str] = None
    projectPath: Optional[str] = None
    comparison: Optional[str] = None
    outputDir: Optional[str] = None
    resolvedConfigPath: Optional[str] = None
    stepOverride: Optional[Dict[str, Any]] = None


class BacterialNaturalEnvelopeTaskOutput(ActionOutputBase):
    n_train: int = 0
    n_holdout: int = 0
    n_query: int = 0
    n_query_outside: int = 0
    n_query_abstain: int = 0
    holdout_in_envelope_rate: Optional[float] = None
    holdout_abstain_rate: Optional[float] = None
    holdout_false_alarm_rate: Optional[float] = None
    claim_boundary: Optional[Annotated[str, Field(max_length=512)]] = None
    scores_csv: Optional[Annotated[str, Field(max_length=4096)]] = None
    summary_json: Optional[Annotated[str, Field(max_length=4096)]] = None
    feature_mode: Literal["bacterial_natural_envelope"] = Field(
        default="bacterial_natural_envelope", max_length=32
    )


class BiomarkerFilterTaskOutput(ActionOutputBase):
    n_genes: int
    outputCsv: str = Field(max_length=1024)
    biomarker_filter: BiomarkerFilterSummary
