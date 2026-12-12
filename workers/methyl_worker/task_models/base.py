"""Shared strict base models for workflow ACTION I/O."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Optional

from methyl_domain.action_result import ArtifactRef
from methyl_domain.coded_ids import validate_sample_code
from methyl_domain.types import MethylSampleRef
from pydantic import AfterValidator, BaseModel, ConfigDict, Field


# Bounded string types for output schemas (W17 / G5 closed output policy).
BoundedCode = Annotated[str, Field(max_length=64)]
CodedSampleId = Annotated[str, Field(max_length=64), AfterValidator(validate_sample_code)]
BoundedStr = Annotated[str, Field(max_length=256)]
BoundedPath = Annotated[str, Field(max_length=4096)]


class ActionOutputBase(BaseModel):
    """Telemetry and branch code fields included in every ACTION output_json."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = Field(default="1.0", pattern=r"^1\.0$")
    action_name: Optional[BoundedStr] = None
    capability: Optional[BoundedStr] = None
    started_at_utc: Optional[datetime] = None
    finished_at_utc: Optional[datetime] = None
    duration_ms: Optional[int] = None
    result_code: int = 0
    exit_code: int = 0
    manifest_path: Optional[BoundedPath] = None
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    status: Literal["ok", "skipped", "failed"] = "ok"
    tool: Optional[BoundedStr] = None
    domainSample: Optional[MethylSampleRef] = None
