"""Pydantic row and parameter models for the omics semantic namespace."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

PATIENT_CODE_TITLE = "Patient Code"
PATIENT_CODE_DESCRIPTION = "Patient Code — the institution-assigned code, never a person's name"
EXTERNAL_ID_DESCRIPTION = (
    "Restricted subject external identifier encrypted via GoliathApp G1 "
    "(secondary partner code per Institution.ExternalIdPurpose; never a personal name, "
    "MRN, SSN, phone, email, or date; use public_individual_id for public archive ids)"
)
PUBLIC_INDIVIDUAL_ID_DESCRIPTION = (
    "Non-restricted public archive individual identifier (e.g. 1000 Genomes / IGSR HG00621), "
    "kept separate from restricted external_id"
)


class DiseaseRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    disease_id: int
    name: str
    parent_id: Optional[int] = None
    meta_object_id: Optional[int] = None


class DiseaseListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_id: Optional[int] = None
    limit: Optional[int] = Field(default=None, ge=1, le=500)


class CustomerRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: int
    name: str
    organization_id: int
    meta_object_id: Optional[int] = None


class CustomerListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: Optional[int] = None
    limit: Optional[int] = Field(default=None, ge=1, le=500)


class PatientRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_id: int
    name: str = Field(title=PATIENT_CODE_TITLE, description=PATIENT_CODE_DESCRIPTION)
    institution_id: Optional[int] = None
    sex: Optional[str] = None
    year_born: Optional[int] = None
    race: Optional[str] = None
    ethnicity: Optional[str] = None
    external_id: Optional[str] = Field(default=None, description=EXTERNAL_ID_DESCRIPTION)
    meta_object_id: Optional[int] = None
    public_individual_id: Optional[str] = Field(
        default=None, description=PUBLIC_INDIVIDUAL_ID_DESCRIPTION
    )


class PatientListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    institution_id: Optional[int] = None
    public_individual_id: Optional[str] = None
    limit: Optional[int] = Field(default=None, ge=1, le=500)


class PatientWritePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(title=PATIENT_CODE_TITLE, description=PATIENT_CODE_DESCRIPTION)
    institution_id: Optional[int] = None
    sex: Optional[str] = None
    year_born: Optional[int] = None
    race: Optional[str] = None
    ethnicity: Optional[str] = None
    external_id: Optional[str] = Field(default=None, description=EXTERNAL_ID_DESCRIPTION)
    public_individual_id: Optional[str] = Field(
        default=None, description=PUBLIC_INDIVIDUAL_ID_DESCRIPTION
    )


class PatientUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_id: int
    name: Optional[str] = Field(
        default=None, title=PATIENT_CODE_TITLE, description=PATIENT_CODE_DESCRIPTION
    )
    institution_id: Optional[int] = None
    sex: Optional[str] = None
    year_born: Optional[int] = None
    race: Optional[str] = None
    ethnicity: Optional[str] = None
    external_id: Optional[str] = Field(default=None, description=EXTERNAL_ID_DESCRIPTION)
    public_individual_id: Optional[str] = Field(
        default=None, description=PUBLIC_INDIVIDUAL_ID_DESCRIPTION
    )


class LabBatchRow(BaseModel):

    model_config = ConfigDict(extra="forbid")

    lab_batch_id: int
    name: Optional[str] = None
    lab_id: Optional[int] = None
    meta_object_id: Optional[int] = None


class StudyRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    study_id: int
    name: Optional[str] = None
    description: Optional[str] = None
    cfg_study_row_id: Optional[int] = None
    status: Optional[str] = None
    study_version: Optional[str] = None
    customer_id: Optional[int] = None
    run_count: Optional[int] = None
    first_run_started_at_utc: Optional[str] = None
    last_run_completed_at_utc: Optional[str] = None


class StudyListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: Optional[int] = None
    status: Optional[str] = None
    limit: Optional[int] = Field(default=None, ge=1, le=500)


class StudyStartRequestParams(BaseModel):
    """Typed parameters for portal.sp_request_study_start (zero raw JSON)."""

    model_config = ConfigDict(extra="forbid")

    study_row_id: int
    stage: Literal["sample_prep", "study_validation"] = "sample_prep"
    workflow_version_id: int
    pipeline_profile_id: Optional[int] = None
    assay_procedure_id: Optional[int] = None
    site_id: Optional[int] = None
    storage_profile_id: Optional[int] = None
    sample_ids: Optional[list[int]] = None
    created_by: Optional[str] = None


class StudyStartRequestRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: int
    status: str
    study_row_id: int
    stage: str
    workflow_version_id: int


class SequencingRunRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequencing_run_id: int
    source_node_execution_id: Optional[int] = None
    workflow_instance_id: Optional[int] = None
    sample_name: Optional[str] = None
    sample_id: Optional[int] = None
    study_id: Optional[int] = None
    lab_batch_id: Optional[int] = None
    run_accession: Optional[str] = None
    fastq_count: Optional[int] = None
    ingested_at_utc: Optional[str] = None
    sample_code: Optional[str] = None


class SequencingRunListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    study_id: Optional[int] = None
    sample_id: Optional[int] = None
    lab_batch_id: Optional[int] = None
    limit: Optional[int] = Field(default=None, ge=1, le=500)


class AlignmentResultRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alignment_result_id: int
    source_node_execution_id: Optional[int] = None
    workflow_instance_id: Optional[int] = None
    sample_name: Optional[str] = None
    sample_id: Optional[int] = None
    study_id: Optional[int] = None
    sequencing_run_id: Optional[int] = None
    aligner_action: Optional[str] = None
    align_engine: Optional[str] = None
    bam_path: Optional[str] = None
    output_dir: Optional[str] = None
    qc_metrics_path: Optional[str] = None
    completed_at_utc: Optional[str] = None
    sample_code: Optional[str] = None


class AlignmentResultListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    study_id: Optional[int] = None
    sample_id: Optional[int] = None
    sequencing_run_id: Optional[int] = None
    align_engine: Optional[str] = None
    limit: Optional[int] = Field(default=None, ge=1, le=500)


class LabBatchListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lab_id: Optional[int] = None
    limit: Optional[int] = Field(default=None, ge=1, le=500)


class GroupRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_id: int
    name: str
    description: Optional[str] = None
    customer_id: Optional[int] = None
    sample_count: int = 0


class GroupListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: Optional[int] = None
    disease_id: Optional[int] = None
    limit: Optional[int] = Field(default=None, ge=1, le=500)


class GroupEnrollmentListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: Optional[int] = None
    limit: Optional[int] = Field(default=None, ge=1, le=500)


class SampleRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_id: int
    patient_id: Optional[int] = None
    customer_id: Optional[int] = None
    disease_id: Optional[int] = None
    sample_name: Optional[str] = None
    age: Optional[float] = None
    bmi: Optional[float] = None
    stage: Optional[str] = None
    meta_object_id: Optional[int] = None
    sample_code: Optional[str] = None


class SampleListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_id: Optional[int] = None
    customer_id: Optional[int] = None
    disease_id: Optional[int] = None
    group_id: Optional[int] = None
    sample_code: Optional[str] = None
    limit: Optional[int] = Field(default=None, ge=1, le=500)


class LabRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lab_id: int
    name: str


class LabListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: Optional[int] = Field(default=None, ge=1, le=500)


class InstitutionRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    institution_id: int
    name: str
    meta_object_id: Optional[int] = None


class InstitutionListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: Optional[int] = Field(default=None, ge=1, le=500)


class InstitutionWritePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str


class InstitutionUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    institution_id: int
    name: Optional[str] = None


class DiseaseWritePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    parent_id: Optional[int] = None


class DiseaseUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    disease_id: int
    name: Optional[str] = None
    parent_id: Optional[int] = None


class CustomerCreatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    organization_id: int


class SampleCreatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_id: int
    customer_id: Optional[int] = None
    disease_id: Optional[int] = None
    sample_code: Optional[str] = None
    sample_name: Optional[str] = None
    age: Optional[int] = None
    bmi: Optional[float] = None
    stage: Optional[str] = None


class GroupAddSamplePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_id: int
    sample_id: int


class LabReagentRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stock_lot_id: int
    organization_id: int
    lab_id: Optional[int] = None
    item_id: int
    item_number: str
    lot_number: Optional[str] = None
    qty_on_hand: float
    unit_cost: Optional[float] = None
    location_code: Optional[str] = None
    bin_code: Optional[str] = None


class LabReagentListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: int
    lab_id: Optional[int] = None
    item_id: Optional[int] = None
    limit: Optional[int] = Field(default=None, ge=1, le=500)


class LabReagentReceivePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: int
    lab_id: Optional[int] = None
    po_line_id: int
    bin_id: int
    qty: float
    lot_number: Optional[str] = None
    unit_price_override: Optional[float] = None


class LabReagentConsumePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: int
    batch_id: int
    stock_lot_id: int
    qty: float
