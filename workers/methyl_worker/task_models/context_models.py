"""Task I/O models for context.* workflow actions."""

from __future__ import annotations

from typing import Any, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, model_serializer

from .base import ActionOutputBase, BoundedCode, BoundedPath, BoundedStr, CodedSampleId


class ResolveProjectTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    projectPath: str
    monteCarloRunsRoot: Optional[str] = Field(
        default=None,
        description="When set with cohortPathsList, materialize centroidSeedGroups.",
    )
    cohortPathsList: Optional[List[Tuple[str, List[str]]]] = Field(
        default=None,
        description="Optional list of (group_label, sample_paths) for MC seed centroids.",
    )


class _ClosedTagged(BaseModel):
    """Closed (``extra="forbid"``) model for a tagged domain value in an action output.

    Wire format matches ``methyl_domain.types.to_tagged_json``: the discriminator is written as
    ``$type`` and unset (None) fields are omitted.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @model_serializer(mode="wrap")
    def _tagged_wire_format(self, handler: Any):  # no return annotation: it would replace the JSON Schema with an open object
        data = {k: v for k, v in handler(self).items() if v is not None}
        if "type" in data and "$type" not in data:
            return {"$type": data.pop("type"), **data}
        return data


class ResolvedSampleRef(_ClosedTagged):
    """Sample handle as ``context.resolve_project`` emits it (``methyl_domain.helpers.groups_from_project``).

    Only ``sampleId`` and ``sampleDir`` are ever set here; the richer ``MethylSampleRef`` fields
    (BAM, QC, methylation matrix, archive) belong to sample-prep outputs, not to this action.
    """

    type: Literal["MethylSampleRef"] = Field(alias="$type", default="MethylSampleRef")
    sampleId: CodedSampleId
    sampleDir: BoundedPath


class ResolvedGroup(_ClosedTagged):
    """Cohort group (``MethylGroup``) with its members, as built by ``groups_from_project``."""

    type: Literal["MethylGroup"] = Field(alias="$type", default="MethylGroup")
    label: BoundedStr
    role: Optional[Literal["control", "disease", "stage", "other"]] = None
    sampleRefs: Optional[List[ResolvedSampleRef]] = None
    count: Optional[int] = Field(default=None, ge=0)
    projectPath: Optional[BoundedPath] = None


class ResolvedComparisonOutput(_ClosedTagged):
    """Materialized comparison (``ResolvedComparison``); the dirs are read by ``bind_resolved_project_paths``."""

    type: Literal["ResolvedComparison"] = Field(alias="$type", default="ResolvedComparison")
    label: BoundedStr
    controlGroup: BoundedStr
    diseaseGroup: BoundedStr
    comparisonLabel: Optional[BoundedStr] = None
    centroid1Dir: BoundedPath
    centroid2Dir: BoundedPath
    detectOutDir: BoundedPath
    mapperOutDir: BoundedPath
    enricherOutDir: BoundedPath
    classifierOutDir: Optional[BoundedPath] = None
    controlSamplePaths: List[BoundedPath] = Field(default_factory=list)
    diseaseSamplePaths: List[BoundedPath] = Field(default_factory=list)


class ResolvedSeedGroup(_ClosedTagged):
    """Monte Carlo centroid seed group (``CentroidSeedGroup``)."""

    type: Literal["CentroidSeedGroup"] = Field(alias="$type", default="CentroidSeedGroup")
    label: BoundedStr
    addSamples: List[BoundedPath] = Field(default_factory=list)
    removeSamples: List[BoundedPath] = Field(default_factory=list)
    centroidDir: BoundedPath


class ResolvedProjectOutput(_ClosedTagged):
    """Typed ``ResolvedProject``: study manifest paths and cohorts (``methyl_domain.types.ResolvedProject``)."""

    type: Literal["ResolvedProject"] = Field(alias="$type", default="ResolvedProject")
    projectPath: BoundedPath = Field(description="Provenance path to the study manifest.")
    groups: List[ResolvedGroup] = Field(default_factory=list)
    comparisons: List[ResolvedComparisonOutput] = Field(default_factory=list)
    chromosomes: List[BoundedCode] = Field(default_factory=list)
    contexts: List[BoundedCode] = Field(default_factory=lambda: ["CG"])
    centroid1Dir: Optional[BoundedPath] = Field(
        default=None,
        description="Shared control centroid dir for the primary comparison when applicable.",
    )
    centroidSeedGroups: Optional[List[ResolvedSeedGroup]] = Field(
        default=None,
        description="Optional MC seed centroid groups when monteCarloRunsRoot is resolved.",
    )


class ResolveProjectTaskOutput(ActionOutputBase):
    resolvedProject: ResolvedProjectOutput = Field(description="Tagged ResolvedProject domain object.")
