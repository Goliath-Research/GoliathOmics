# Clinical Minimum-Necessary Review (O10)

This decision record fulfills **O10** of the [HIPAA compliance plan](hipaa-compliance-plan.md#77-phase-c--de-identification-and-results-tier) and drives the schema constraints and intake validator (**O7**) and the history clean-up rules (**O11**). Every column in `database/schema/01_portal_clinical_schema.sql` (plus `portal."Samples"."Extras"` from `database/schema/02_portal_sample_extras_schema.sql`) is assigned one of four destinations:

- **`tier 1 only`** — Remains inside the covered entity / honest broker / identity vault (never enters the Tier 2 results tier and is excluded from `omics_clinical.record_history` by O11).
- **`results tier as-is`** — Permitted in the Tier 2 results tier under Safe Harbor (45 CFR § 164.514(b)) and/or random coded-ID rules (§ 164.514(c), O21–O23), subject to `RequiredByStudy` gating where noted.
- **`results tier generalized`** — Permitted in the Tier 2 results tier only after Safe Harbor generalization (for example age capped at 90 meaning 90+, year-only dates, state-or-coarser geography, derived BMI, or closed QC allow-lists).
- **`dropped`** — Not stored in Tier 2 results rows; purged or omitted from results-tier sync and history.

Tier 2 clinical fields are classified `Sensitivity = 'sensitive'` (O24), while fields marked **Encrypt after G1** below (`omics/Patient.external_id` and `omics/Patient.year_born`) are promoted to `Sensitivity = 'restricted'` (O11 + GoliathApp `88d788a` G1 live write/read encryption via `database/schema/33_omics_erasure_and_restricted_fields.sql` and `src/goliath_omics/seed/meta_classes.py`) so `"Meta"."ObjValues"` and `"Meta"."ObjValuesHistory"` store AES-256-GCM ciphertext only.

---

## Clinical Subject and Sample Tables

### `portal."Patients"` (`01_portal_clinical_schema.sql:119-129`)

| Column | Type | Destination | Safe Harbor Category (O7) | `RequiredByStudy` | History (O11) & Rationale |
| --- | --- | --- | --- | --- | --- |
| `ID` | `integer` | `results tier as-is` | N/A (surrogate key) | No | Internal surrogate PK; non-identifying. |
| `InstitutionID` | `integer` | `results tier as-is` | N/A (foreign key) | No | FK to `portal."Institutions"`; required for O22/O23 policy lookup. |
| `Name` | `varchar(50)` | `results tier as-is` | `categorical` (coded ID) | Yes | Relabeled **Patient Code** (O21); validated random code (O22/O23), never a person's name. Encrypt after G1 if Option 3 vault holds linkable codes. |
| `ExternalID` | `varchar(64)` | `results tier as-is` (purpose-gated) / `dropped` when `not_used` | `categorical` (coded ID) | Study-gated | Allowed only for documented O22 `external_id_purpose` (`public_archive_accession` or `secondary_partner_code`); refused when `not_used`. Never holds MRN/SSN/name. Encrypt after G1. |
| `YearBorn` | `integer` | `tier 1 only` | `not_allowed` | No | Replaced in Tier 2 by `Samples.Age` (age at collection capped at 90). Exact birth year combined with collection year reveals ages > 89. Excluded from `omics_clinical.record_history` (O11). |
| `Sex` | `varchar(1)` | `results tier as-is` | `categorical` | Study-gated | Closed enum (`M`, `F`, `O`, `U`); included only when `RequiredByStudy = true` in `DiseaseFieldContract`. |
| `Race` | `varchar(50)` | `results tier as-is` | `categorical` | Study-gated | Closed categorical taxonomy; included only when `RequiredByStudy = true`. |
| `Ethnicity` | `varchar(50)` | `results tier as-is` | `categorical` | Study-gated | Closed categorical taxonomy; included only when `RequiredByStudy = true`. |

### `portal."Samples"` (`01_portal_clinical_schema.sql:176-189`, `02_portal_sample_extras_schema.sql`)

| Column | Type | Destination | Safe Harbor Category (O7) | `RequiredByStudy` | History (O11) & Rationale |
| --- | --- | --- | --- | --- | --- |
| `ID` | `integer` | `results tier as-is` | N/A (surrogate key) | No | Internal surrogate PK. |
| `PatientID` | `integer` | `results tier as-is` | N/A (foreign key) | No | FK to `portal."Patients"`. |
| `CustomerID` | `integer` | `results tier as-is` | N/A (foreign key) | No | FK to `portal."Customers"` (tenant scoping). |
| `SampleName` | `varchar(128)` | `results tier as-is` | `categorical` (coded ID) | Yes | Partner-assigned random sample code (O5/O22); validated at intake. |
| `Age` | `integer` | `results tier generalized` | `age_capped_90` | Study-gated | Age at collection in years, integer `0..90` where `90` means **90 or older** (45 CFR § 164.514(b)(2)(i)(C)). Any age > 90 is refused by O7 and CHECK constraint. |
| `Height` | `integer` | `tier 1 only` | `not_allowed` (unless explicitly contracted as `numeric_measure`) | Study-gated (default off) | Replaced by `BMI` unless a study explicitly requires anthropometrics; excluded from `omics_clinical.record_history` (O11). |
| `Weight` | `integer` | `tier 1 only` | `not_allowed` (unless explicitly contracted as `numeric_measure`) | Study-gated (default off) | Replaced by `BMI` unless a study explicitly requires anthropometrics; excluded from `omics_clinical.record_history` (O11). |
| `BMI` | `double precision` | `results tier as-is` | `numeric_measure` | Study-gated | Derived covariate (`0 < BMI < 150`); replaces `Height`/`Weight` by default. |
| `DiseaseID` | `integer` | `results tier as-is` | N/A (foreign key) | No | FK to `portal."Diseases"`. |
| `Stage` | `varchar(50)` | `results tier as-is` | `categorical` | Study-gated | Clinical disease stage covariate (closed enum in results tier). |
| `analyte_id` | `bigint` | `results tier as-is` | N/A (foreign key) | No | FK to `cfg.analyte` assay catalog. |
| `Extras` | `jsonb` | `results tier generalized` | Per-key contract (O7) | Study-gated | Every key must be declared in `portal."DiseaseFieldContract"` with an allowed `SafeHarborCategory`; free-text or undeclared keys are refused whole-batch by `omics/ResultsIntake.Validate`. |

### `portal."SamplesBreastCancer"` (`01_portal_clinical_schema.sql:191-197`)

| Column | Type | Destination | Safe Harbor Category (O7) | `RequiredByStudy` | History (O11) & Rationale |
| --- | --- | --- | --- | --- | --- |
| `ID` | `integer` | `results tier as-is` | N/A (PK/FK) | No | FK to `portal."Samples"`. |
| `ER_Status` | `boolean` | `results tier as-is` | `categorical` | Study-gated | Receptor covariate kept for breast cancer studies. |
| `PR_Status` | `boolean` | `results tier as-is` | `categorical` | Study-gated | Receptor covariate kept for breast cancer studies. |
| `HER2_Status` | `boolean` | `results tier as-is` | `categorical` | Study-gated | Receptor covariate kept for breast cancer studies. |

### `portal."SamplesProstateCancer"` (`01_portal_clinical_schema.sql:199-205`)

| Column | Type | Destination | Safe Harbor Category (O7) | `RequiredByStudy` | History (O11) & Rationale |
| --- | --- | --- | --- | --- | --- |
| `ID` | `integer` | `results tier as-is` | N/A (PK/FK) | No | FK to `portal."Samples"`. |
| `PSA` | `double precision` | `results tier as-is` | `numeric_measure` | Study-gated | Clinical biomarker covariate (`PSA >= 0`). |
| `DRE` | `boolean` | `results tier as-is` | `categorical` | Study-gated | Binary exam covariate. |
| `GleasonScore` | `varchar(10)` | `results tier as-is` | `categorical` | Study-gated | Closed clinical score covariate (e.g. `3+3`, `3+4`, `4+3`, `4+4`, `4+5`, `5+4`, `5+5`). |

---

## Sample Import Staging Tables

### `portal."SampleImportBatch"` (`01_portal_clinical_schema.sql:144-159`)

| Column | Type | Destination | Safe Harbor Category (O7) | `RequiredByStudy` | History (O11) & Rationale |
| --- | --- | --- | --- | --- | --- |
| `ID` | `integer` | `results tier as-is` | N/A (surrogate key) | No | Internal batch key. |
| `DiseaseID` | `integer` | `results tier as-is` | N/A (foreign key) | No | FK to `portal."Diseases"`. |
| `CustomerID` | `integer` | `results tier as-is` | N/A (foreign key) | No | FK to `portal."Customers"`. |
| `InstitutionID` | `integer` | `results tier as-is` | N/A (foreign key) | No | FK to `portal."Institutions"`. |
| `CreatedBy` | `integer` | `results tier as-is` | N/A (actor key) | No | Portal user ID who ran import. |
| `FileName` | `varchar(260)` | `tier 1 only` | `not_allowed` | No | Source filenames may contain site/patient identifiers; excluded from `omics_clinical.record_history` (O11). |
| `FileHash` | `bytea` | `results tier as-is` | N/A (hash) | No | Cryptographic digest of import file. |
| `Status` | `varchar(20)` | `results tier as-is` | `categorical` | No | Operational import status. |
| `Mode` | `varchar(20)` | `results tier as-is` | `categorical` | No | Operational import mode. |
| `MappingJson` | `text` | `dropped` | `not_allowed` | No | May reference partner source headers; excluded from `omics_clinical.record_history` (O11) and not mirrored to results tier. |
| `RowCount` | `integer` | `results tier as-is` | `numeric_measure` | No | Batch row count. |
| `CreatedAt` | `timestamptz` | `results tier as-is` | N/A (platform UTC timestamp) | No | Platform operational timestamp. |
| `UpdatedAt` | `timestamptz` | `results tier as-is` | N/A (platform UTC timestamp) | No | Platform operational timestamp. |

### `portal."SampleImportRow"` (`01_portal_clinical_schema.sql:161-174`)

| Column | Type | Destination | Safe Harbor Category (O7) | `RequiredByStudy` | History (O11) & Rationale |
| --- | --- | --- | --- | --- | --- |
| `ID` | `integer` | `results tier as-is` | N/A (surrogate key) | No | Internal staging key. |
| `BatchID` | `integer` | `results tier as-is` | N/A (foreign key) | No | FK to `portal."SampleImportBatch"`. |
| `RowNo` | `integer` | `results tier as-is` | `numeric_measure` | No | 1-based row index. |
| `RawJson` | `text` | `tier 1 only` (purged after import) | `not_allowed` | No | Must never hold Tier 1 fields in Tier 2; purged immediately after import completes and excluded from `omics_clinical.record_history` (O11). |
| `CanonicalJson` | `text` | `tier 1 only` (purged after import) | `not_allowed` | No | Purged immediately after import completes and excluded from `omics_clinical.record_history` (O11). |
| `Status` | `varchar(20)` | `results tier as-is` | `categorical` | No | Operational row status (`accepted`, `refused`). |
| `ErrorsJson` | `text` | `dropped` | `not_allowed` | No | Replaced by closed reason codes in `omics_clinical.results_intake_ledger` (never echoes values); excluded from `omics_clinical.record_history` (O11). |
| `ConflictsJson` | `text` | `dropped` | `not_allowed` | No | Replaced by closed reason codes; excluded from `omics_clinical.record_history` (O11). |
| `Action` | `varchar(20)` | `results tier as-is` | `categorical` | No | Operational action code. |
| `CreatedPatientID` | `integer` | `results tier as-is` | N/A (foreign key) | No | Resulting `Patients.ID`. |
| `CreatedSampleID` | `integer` | `results tier as-is` | N/A (foreign key) | No | Resulting `Samples.ID`. |

---

## Lab, Metadata, and Structural Tables (Non-Subject)

### `portal."LabSamples"` (`01_portal_clinical_schema.sql:110-117`)

| Column | Type | Destination | Safe Harbor Category (O7) | `RequiredByStudy` | History (O11) & Rationale |
| --- | --- | --- | --- | --- | --- |
| `ID` | `integer` | `results tier as-is` | N/A (surrogate key) | No | Internal surrogate PK. |
| `SampleID` | `integer` | `results tier as-is` | N/A (foreign key) | No | FK to `portal."Samples"`. |
| `BatchID` | `integer` | `results tier as-is` | N/A (foreign key) | No | FK to `portal."Batches"`. |
| `Sample` | `varchar(128)` | `results tier as-is` | `categorical` (coded ID) | No | Coded lab sample identifier (O5). |
| `AlignmentQC` | `jsonb` | `results tier generalized` | Closed QC allow-list (O8) | No | Must contain only O8 allow-listed numeric/enum QC metrics (no source paths, filenames, or read headers). |

### Reference and Operational Catalog Tables

All columns in the following catalog/structural tables hold organization, disease, contract, or operational metadata rather than individual subject clinical data, and remain `results tier as-is`:

| Table | Columns | Destination | Notes |
| --- | --- | --- | --- |
| `portal."Batches"` | `ID`, `Name`, `LabID` | `results tier as-is` | Processing batch catalog (`Name` is coded batch ID, no subject identifiers). |
| `portal."CustomerInstitutions"` | `CustomerID`, `InstitutionID` | `results tier as-is` | Join table. |
| `portal."Customers"` | `ID`, `Name`, `OrganizationID` | `results tier as-is` | Tenant/customer metadata. |
| `portal."DiseaseDataSource"` | `ID`, `DiseaseID`, `SourceType`, `SourceObject`, `SubtypeTable`, `KeyField`, `CustomerParamName`, `DiseaseParamName`, `IsActive`, `CreatedAt`, `UpdatedAt` | `results tier as-is` | Semantic data source configuration. |
| `portal."DiseaseFieldContract"` | `ID`, `DiseaseID`, `FieldName`, `FieldCaption`, `DataType`, `IsBaseField`, `DisplayOrder`, `ColumnWidth`, `IsVisible`, `IsFilterable`, `FilterOperatorDefault`, `FilterEditorKind`, `IsSortable`, `IsEditable`, `IsRequired`, `ValidationJson`, `LookupQuery`, `TargetEntity`, `TargetColumn`, `CollectionName`, `ValueStoreMode`, `MergeStrategy`, `IsActive`, `CreatedAt`, `UpdatedAt`, **`SafeHarborCategory`** (O7), **`RequiredByStudy`** (O7) | `results tier as-is` | Per-disease clinical field contract enforced by `omics/ResultsIntake.Validate` (O7). |
| `portal."Diseases"` | `ID`, `Name`, `ParentID` | `results tier as-is` | Disease taxonomy. |
| `portal."Groups"` | `ID`, `Name`, `Description`, `CustomerID` | `results tier as-is` | Study cohort groups (no subject identifiers in `Name`/`Description`). |
| `portal."GroupSamples"` | `GroupID`, `SampleID` | `results tier as-is` | Join table. |
| `portal."InstitutionLabs"` | `InstitutionID`, `LabID` | `results tier as-is` | Join table. |
| `portal."Institutions"` | `ID`, `Name` | `results tier as-is` | Partner institution catalog (code policy & attestation attached via O22/O23). |
| `portal."Labs"` | `ID`, `Name` | `results tier as-is` | Sequencing/processing lab catalog. |
| `portal."project"` | `project_id`, `customer_id`, `project_key`, `display_name`, `project_path`, `archive_profile_key`, `status`, `created_at_utc`, `updated_at_utc` | `results tier as-is` | Project registry (`project_path` uses coded study paths only per O5/O9). |

---

## Summary of Tier 1 Excluded Columns Enforced by O11

The following columns are stripped from `before_doc` and `after_doc` by `omics_clinical.fn_record_history_scrub_doc()` in `database/schema/20_omics_clinical_record_history.sql` and targeted by `omics_clinical.sp_record_history_purge_tier1()`:

1. `portal.Patients`: `YearBorn`
2. `portal.Samples`: `Height`, `Weight`
3. `portal.SampleImportRow`: `RawJson`, `CanonicalJson`, `ErrorsJson`, `ConflictsJson`
4. `portal.SampleImportBatch`: `FileName`, `MappingJson`

## Related Documents

- [HIPAA compliance plan](hipaa-compliance-plan.md)
- [HIPAA implementation status](hipaa-status.md)
- [Database population (PostgreSQL)](../architecture/database-population.md)
