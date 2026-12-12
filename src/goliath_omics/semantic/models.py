"""Pydantic row and parameter models for the omics semantic namespace."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

PATIENT_CODE_TITLE = "Patient Code"
PATIENT_CODE_DESCRIPTION = "Patient Code — the institution-assigned code, never a person's name"
EXTERNAL_ID_DESCRIPTION = (
    "Institution external identifier (public archive accession or secondary partner code "
    "per Institution.ExternalIdPurpose; never a personal name, MRN, SSN, phone, email, or date)"
)


class DiseaseRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    disease_id: int
    name: str
    parent_id: Optional[int] = None


class DiseaseListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_id: Optional[int] = None


class CustomerRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: int
    name: str
    organization_id: int


class CustomerListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: Optional[int] = None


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


class PatientListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    institution_id: Optional[int] = None


class PatientWritePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(title=PATIENT_CODE_TITLE, description=PATIENT_CODE_DESCRIPTION)
    institution_id: Optional[int] = None
    sex: Optional[str] = None
    year_born: Optional[int] = None
    race: Optional[str] = None
    ethnicity: Optional[str] = None
    external_id: Optional[str] = Field(default=None, description=EXTERNAL_ID_DESCRIPTION)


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


class LabBatchRow(BaseModel):

    model_config = ConfigDict(extra="forbid")

    lab_batch_id: int
    name: Optional[str] = None
    lab_id: Optional[int] = None


class StudyRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    study_id: int
    name: Optional[str] = None
    status: Optional[str] = None
    study_version: Optional[str] = None


class LabBatchListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lab_id: Optional[int] = None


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


class GroupEnrollmentListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: Optional[int] = None


class SampleRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_id: int
    patient_id: int
    customer_id: Optional[int] = None
    disease_id: Optional[int] = None
    sample_name: Optional[str] = None
    age: Optional[float] = None
    bmi: Optional[float] = None
    stage: Optional[str] = None


class SampleListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: Optional[int] = None
    disease_id: Optional[int] = None
    group_id: Optional[int] = None


class LabRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lab_id: int
    name: str


class LabListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InstitutionRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    institution_id: int
    name: str


class InstitutionListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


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
