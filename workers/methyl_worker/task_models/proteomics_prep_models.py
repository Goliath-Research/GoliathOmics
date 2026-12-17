"""Strict Pydantic models for proteomics sample-prep + modeling actions."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from .base import ActionOutputBase, BoundedCode, BoundedPath, BoundedStr, CodedSampleId
from .sample_prep_models import GuardrailsOutput


class DiannTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "ProteomicsDiann"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = None
    executionScopeId: Optional[str] = None
    resolvedConfig: Optional[dict] = None


class SageTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "ProteomicsSage"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = None
    executionScopeId: Optional[str] = None
    resolvedConfig: Optional[dict] = None


class IngestPanelTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "ProteomicsIngestPanel"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = None
    executionScopeId: Optional[str] = None
    resolvedConfig: Optional[dict] = None
    panelPath: Optional[str] = None
    panelFormat: str = "open"


class RegisterAbundanceTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "ProteomicsRegisterAbundance"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = None
    executionScopeId: Optional[str] = None
    resolvedConfig: Optional[dict] = None
    source: str = "diann"


class ProteomicsQcTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "ProteomicsQc"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = None
    executionScopeId: Optional[str] = None
    resolvedConfig: Optional[dict] = None


class DlRescoreTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "ProteomicsProsit"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = None
    executionScopeId: Optional[str] = None
    resolvedConfig: Optional[dict] = None


class CasanovoTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "ProteomicsCasanovo"
    sampleId: CodedSampleId
    sampleDir: str
    projectPath: Optional[str] = None
    project: Optional[str] = None
    executionScopeId: Optional[str] = None
    resolvedConfig: Optional[dict] = None


class ProteinDeSelectTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "ProteinDeSelect"
    project: Optional[str] = None
    projectPath: Optional[str] = None
    comparison: Optional[str] = None
    outputDir: Optional[str] = None
    resolvedConfigPath: Optional[str] = None
    stepOverride: Optional[dict] = None


class DiannTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedStr] = None
    reportTsv: Optional[BoundedPath] = None


class SageTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedStr] = None
    reportTsv: Optional[BoundedPath] = None
    lfqTsv: Optional[BoundedPath] = None


class AbundanceTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedStr] = None
    abundanceH5: Optional[BoundedPath] = None
    n_proteins: int = 0
    source: Optional[BoundedCode] = None


class DlRescoreTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedStr] = None
    reportTsv: Optional[BoundedPath] = None
    n_ids_before: Optional[int] = None
    n_ids_after: Optional[int] = None


class CasanovoTaskOutput(ActionOutputBase):
    sampleId: Optional[BoundedStr] = None
    peptidesCsv: Optional[BoundedPath] = None
    n_peptides: int = 0


class ProteomicsQcTaskOutput(ActionOutputBase):
    sampleId: CodedSampleId
    qcPath: str = Field(max_length=1024)
    guardrails: GuardrailsOutput
    proteomicsQcPass: Optional[bool] = None


class ProteinDeSelectTaskOutput(ActionOutputBase):
    comparison: Optional[BoundedStr] = None
    control_label: Optional[BoundedStr] = None
    disease_label: Optional[BoundedStr] = None
    n_control: int = 0
    n_disease: int = 0
    n_proteins_selected: int = 0
    balanced_accuracy: Optional[float] = None
    protein_panel_csv: Optional[BoundedPath] = None
    feature_mode: str = Field(default="proteomics_abundance", pattern=r"^[A-Za-z0-9_.-]{1,64}$")
