# GoliathOmics domain PostgreSQL schema

Canonical ordered DDL for the omics child app (clinical portal tables, cfg analyte catalog, and related APIs).

Apply after GoliathApp platform schema:

```bash
export PGHOST=... PGDATABASE=... PGUSER=... PGPASSWORD=...
./scripts/apply_domain_schema.sh
```

Release bundles still ship `omics-sql/sql_pg/*.sql` under legacy filenames (symlinks from `workflow_engine/sql_pg/`). Apply order is defined in `scripts/domain_schema_order.sh`.

One-off migrations under `workflow_engine/sql_pg/migrations/` are not part of the apply list.

## Clinical record history

`20_omics_clinical_record_history.sql` keeps a history row for every insert, update and delete on
the clinical tables (`portal."Patients"`, `"Samples"`, `"Institutions"` and the other tables from
`01_portal_clinical_schema.sql`, plus every `omics_clinical.*` table) in
`omics_clinical.record_history`: row key, before and after documents, acting portal user and
session (when GoliathApp's session resolve sets `goliath.actor_user_id` / `goliath.actor_session_id`),
database role and transaction id. Updates that change nothing are not recorded. The first apply
records existing rows as `baseline` entries.

With GoliathApp's history ledger installed (`portal.sp_ledger_register`), the table is registered
as the ledger `omics_clinical.record_history`: append-only, hash-chained and checked by
`portal.fn_ledger_verify_all()`. Without it the table is append-only through its own guard; re-run
the file after updating GoliathApp to register the ledger and chain the rows already recorded.

## Sequencing runs and alignment results

`22_omics_run_alignment_objects.sql` records workflow facts as Meta objects:

- **`omics/SequencingRun` (parent `platform/Batch`).** One object per succeeded `sample.download_fastq` step. Fields: sample, study, FASTQ files, run accession and ingest time.
- **`omics/AlignmentResult` (parent `platform/Document`).** One object per succeeded alignment step (`sample.parabricks_fq2bam` for Clara Parabricks or GoliathAlign, `sample.parabricks_rna_fq2bam`, `sample.parabricks_giraffe`, `sample.docker_align`, `sample.methylgrapher_wgbs_align`). It links to its run, sample and study, and records the BAM, output directory, QC metrics file and completion time.

`omics_clinical.wf_meta_object_source` lists the source actions. `omics_clinical.wf_meta_object_link` keeps one row per source node execution and class, so each writer is idempotent per wf row.

The writers are SQL class methods (`RecordFromNodeExecution`, `Backfill`). They run from an AFTER trigger on `wf.node_execution` when a source step succeeds. A writer error is reported as a warning and never fails the engine. Such a row stays in `omics_clinical.v_run_alignment_pending`.

Objects are written with `"Meta".sp_obj_insert` / `sp_obj_update`, so `"Meta"."ObjValuesHistory"` (GoliathApp H2) records every change.

For rows that existed before the trigger, run the official backfill. It only derives from real rows and is a no-op when rerun:

```bash
./scripts/omics_run_alignment_backfill.sh            # dry run: what would be created
./scripts/omics_run_alignment_backfill.sh --apply
```

## HIPAA Phase B — classification, coded IDs, consent, and DUA (23–25)

- **`23_omics_field_sensitivity_and_audit.sql` (O21, O24, O13):** Relabels `omics/Patient.name` as "Patient Code", marks Omics clinical fields `'sensitive'` (never `'restricted'`), enables `"Meta"."Classes"."AuditReads"` on `omics/Patient` and `omics/Sample`, and binds `portal.semantic_entity.audit_object_id_key` (`patient_id`, `sample_id`) for GoliathApp G4 read-audit object IDs.
- **`24_omics_identifier_code_policy.sql` (O22, O23):** Registers `omics/IdentifierCodePolicy` (`Validate`) and `omics/InstitutionCodeAttestation` (`Attest`, `Withdraw`, `ExpireDue`), adds typed `omics/Institution` code-policy fields, records rejected attempts by rule hit only (`omics_clinical.identifier_code_rejection_log`), and enforces code validation and active institution attestation on patient creation/update and Meta mirroring.
- **`25_omics_consent_and_dua.sql` (O12):** Registers `omics/DataUseAgreement` (`Create`, `Expire`), `omics/ConsentAttestation` (`Record`, `Withdraw` -> opens `omics_clinical.erasure_request`), and `omics/Study.CheckAuthorization` (`fn_study_check_authorization` / `sp_study_assert_authorized`).

## HIPAA Phase C — de-identification, results tier, egress, and history clean-up (26–29)

- **`26_omics_results_intake.sql` (O7):** Extends `portal."DiseaseFieldContract"` with `SafeHarborCategory` and `RequiredByStudy`, adds Safe Harbor CHECK constraints (`Age` 0–90 capped at 90+, ranges), creates typed `omics_clinical.results_clinical_record` (trigger-gated, no free-text clinical columns), registers `omics/ClinicalFieldContract` and `omics/ResultsIntake` (`Validate`, `WriteBatch`, `ImplKind = 'sql'`), and creates the append-only value-free `omics_clinical.results_intake_ledger`.
- **`27_omics_file_kinds_and_deid.sql` (O14, O8, O15):** Registers `omics/FileKind` (with BAM enforced never exportable), `omics/DeidentificationDetermination` (`Record`, `Revoke`, `ExpireDue`, `CheckFileKind`), `omics/ExportBatch`, `omics/IntakeBatch` (`Admit`), append-only `omics/GateRecord`, and `omics/CpgMatrixPolicy` (`Apply`) with `AuditReads = true`.
- **`28_omics_egress_policy.sql` (O9):** Registers `omics/EgressPolicy` (`Mode` `enforce`/`report_only`, `Check`) and the append-only content-free `omics_clinical.egress_ledger`.
- **`29_omics_history_cleanup.sql` & `20_omics_clinical_record_history.sql` (O11):** Excludes O10 tier-1-only columns (`Patients.YearBorn`, `Samples.Height`/`Weight`, `SampleImportRow.RawJson`/`CanonicalJson`/`ErrorsJson`/`ConflictsJson`, `SampleImportBatch.FileName`/`MappingJson`) from `omics_clinical.record_history` and Meta patient mirroring, adds `sp_sample_import_purge_staging()`, and provides the authorized tombstone purge `sp_record_history_purge_tier1()` preserving `portal.fn_ledger_verify_all() = 0`.

## HIPAA Phase D — on-prem workers and remote administration (30)

- **`30_omics_remote_admin_session.sql` (O17):** Seeds partner approver role `partner_site_admin`, registers Meta class `omics/RemoteAdminSession` (`AuditReads = true`, typed fields including `site_id` relation to `omics/Institution` and `scope` enum `restart_service`/`read_service_logs`/`upgrade_release`/`diagnose`) with SQL methods `Request` (`RequiresStepUp = true`), `Approve` (partner role only, no self-approval), `Close`, `Review` (no self-review), and `ExpireDue` (expired/closed sessions cannot be resumed), plus the append-only M8 lifecycle ledger `omics_clinical.remote_admin_session_event`. Remote administration occurs only through the partner's access path with partner-issued named accounts and MFA, with zero read access to partner storage.

## HIPAA Phase E-1 — external storage inventory and integrity (31)

- **`31_omics_storage_inventory_and_integrity.sql` (S1, S5):** Registers Meta classes `omics/StorageVendor` (`Upsert`, `baa_status` enum, `baa_checked_at_utc`, evidence SHA-256), `omics/StorageLocation` (`Upsert`, `vendor_id` relation, `kind` enum, `tier` 1|2, capability flags with `verified_at_utc`, GoliathApp `cfg.credential` reference, and DB trigger + method guard refusing Tier-1 locations unless vendor `baa_status = 'signed'`), and `omics/StoredObject` (`AuditReads = true`, `location_id` & `file_kind_code` relations, UUID object key, O22-validated `subject_code`, `plaintext_sha256`, `ciphertext_sha256`, S4 `data_key_id`, `locked_until_utc`, append-only M8 ledger `omics_clinical.stored_object_event`, and SQL methods `Register`, `Verify` opening a `platform/SecurityIncident` via `portal.sp_session_incident_open` on mismatch, and `Delete` refusing deletion while locked).

## HIPAA Phase E-2 — external storage monitoring, scanning, and retention (32)

- **`32_omics_storage_monitoring_and_retention.sql` (S6, S7, S8, S9, S10):** Adds S8 `non_logging_policy` (`provider_logged`, `no_study_data`, `ciphertext_only`, `container_disk_ephemeral`) + `SetNonLoggingPolicy` on `omics/StorageLocation` with DB trigger enforcement rejecting study objects on `no_study_data`/`container_disk_ephemeral` and plaintext on `ciphertext_only`; registers `omics/ProviderLogSource` (`Upsert`, `Ingest`, `CheckDeliveryGap`, append-only M3 ledger `omics_clinical.provider_access_log` with exact-once deduplication, and partner read-only coded view `v_partner_coded_provider_access_log`); registers `omics/StorageReconciliation` (`Run`, `Escalate` attaching `portal.storage_access_audit` evidence via `portal.sp_session_incident_attach_evidence` and reporting per-location S8 logging status); adds `omics/StoredObject.ScanMetadata` and `omics/ResultsIntake.Rescan` (append-only `omics_clinical.tier2_content_scan_ledger`, opening a `platform/SecurityIncident` on any PHI/Safe Harbor/key-format hit); and registers `omics/StorageRetentionPolicy` (`Upsert`, `PurgeExpired`, `ShredSubject` calling `portal.sp_session_shred_subject` while respecting `LegalHold` and deferring locked objects).

## HIPAA Phase F — subject erasure and restricted field promotion (33)

- **`33_omics_erasure_and_restricted_fields.sql` (O19, O11 G1):** Promotes O10 restricted Meta fields (`omics/Patient.external_id`, `omics/Patient.year_born`) to `"Meta"."Fields"."Sensitivity" = 'restricted'` (now that GoliathApp `88d788a` G1 live write/read encryption is active) and updates `sp_meta_mirror_patient` so legacy SQL mirroring never writes plaintext into restricted Meta fields (`"Meta"."ObjValues"` and `"Meta"."ObjValuesHistory"` store `$goliath_enc=v1` AES-256-GCM ciphertext only); registers Meta class `omics/ErasureRequest` (`AuditReads = true`, `study_id` relation, non-deletable via DB triggers on both `omics_clinical.erasure_request` and `"Meta"."Objs"`, append-only M8 ledger `omics_clinical.erasure_request_event`, and `omics_clinical.subject_legal_hold`) with `ImplKind = 'sql'` methods `Open`, `Execute` (`RequiresStepUp = true`; enforces S10 + study/subject + platform legal holds, preserves `platform/ElectronicSignature` records, deletes `omics_clinical.results_clinical_record` rows, invokes S10 `ShredSubject` + `portal.sp_session_shred_subject`, and purges `omics_clinical.record_history` via authorized tombstone purge), and `Verify` (asserts 0 active results/unlocked objects/active keys, `'shredded'` read state, and `portal.fn_ledger_verify_all() = 0`).

## Semantic UI Phase 4 — child-app adoption (16, 34)

- **`16_omics_portal_host_nav.sql`:** Registers dynamic `/app/entities/omics/<entity_code>` NavTree nodes (`FrameKey = 'semantic_entity'`) for all 12 omics semantic entities, grants `Role2Node` to `organization_admin` and `god_architect`, upserts `portal.semantic_nav_binding`, and removes legacy hand-written `/app/omics/*` nav nodes once dynamic nav covers them.
- **`34_omics_semantic_ui_phase4.sql`:** Adds `customer_id` (`omics/ref/customer`) to `omics/Study` and `lab_batch_id` (`omics/ref/lab_batch`) to `omics/SequencingRun` plus HIPAA sensitivity on `omics/SequencingRun` and `omics/AlignmentResult`; defines `omics_clinical.fn_semantic_{lab_batch,study,sequencing_run,alignment_result}_list` and typed `fn_semantic_study_request_start` (wrapping `portal.sp_request_study_start`, zero raw JSON); registers `study.request_start` (`wf.workflow_action` + `wf.workflow_action_schema` + `omics/Study.request_study_start` Meta method + `portal.semantic_action_binding`); seeds bidirectional `Meta.MetaLinks` across `Customer -> Study -> Patient/Sample -> LabBatch -> SequencingRun -> AlignmentResult` and syncs into `portal.semantic_relation`; and seeds 4 SSE-backed `platform/EntityDashboardTemplate` bindings (`omics_study_operations`, `omics_lab_batch_operations`, `omics_sequencing_run_operations`, `omics_alignment_result_operations`).
- **`35_omics_semantic_meta_key.sql`:** Exposes `meta_object_id` (`"MetaObjectID"`, `NULL` when unmapped) on the clinical views and `omics_clinical.fn_semantic_{customer,disease,patient,sample,lab_batch,institution}_list` functions, updates `omics_clinical.fn_semantic_attribute_fields()` to classify `role = 'meta_key'` as `'object_id'`, and upserts `portal.semantic_attribute` (`code = 'meta_object_id'`, `role = 'meta_key'`) for all 6 legacy-keyed omics entities per GoliathApp PR #168.
- **`36_omics_restricted_source_columns.sql` (O11 / G1 source encryption):** Adds non-restricted `portal."Patients"."PublicIndividualID"` + `omics/Patient.public_individual_id` (and O22 validation support) so public archive individual IDs (e.g. ENA/1000 Genomes `HG00621`) stay separate from restricted `external_id`; installs fail-closed `BEFORE INSERT OR UPDATE` trigger `trg_patients_forbid_plaintext_restricted` refusing plaintext writes into `portal."Patients"."ExternalID"` and `"YearBorn"` (while allowing migration NULLing); excludes `ExternalID` alongside `YearBorn` from `omics_clinical.record_history`; updates `sp_meta_mirror_patient` to preserve existing `$goliath_enc=v1` ciphertext envelopes on restricted Meta fields; and updates `v_patient`, `fn_semantic_patient_list`, `fn_semantic_patient_create`, and `fn_semantic_patient_update` to expose `public_individual_id` while failing closed on plaintext `external_id`/`year_born` writes. Legacy plaintext copies in `"Meta"."ObjValuesHistory"` and `omics_clinical.record_history` are redacted in place (after live migration) via `scripts/scrub_patient_restricted_history.py`.
- **`37_omics_sample_code_and_restricted_fields.sql` (Sample identifiers & G1 quasi-identifier encryption — HIPAA-aligned safeguards):** Adds server-generated, unique, O22-compliant non-identifying `portal."Samples"."SampleCode"` (`omics_clinical.fn_generate_sample_code()`, format `SMP-<2 letters><6 base32>`) and `sample_code` on `omics/Sample`, `omics/SequencingRun`, and `omics/AlignmentResult` (`Sensitivity = 'none'`); promotes `omics/Sample` quasi-identifiers (`sample_name`, `age`, `height`, `weight`, `extras`) to `Sensitivity = 'restricted'` (GoliathApp G1 AES-256-GCM ciphertext-only); installs fail-closed `BEFORE INSERT OR UPDATE` trigger `trg_samples_forbid_plaintext_restricted` refusing plaintext writes into `portal."Samples"."SampleName"`, `"Age"`, `"Height"`, `"Weight"`, and `"Extras"` (while allowing migration NULLing); excludes all 5 restricted columns from `omics_clinical.record_history`; updates `sp_meta_mirror_sample` (`Label = SampleCode`, preserving `$goliath_enc=v1` envelopes), `fn_run_alignment_context`, `sp_sequencing_run_record`, `sp_alignment_result_record` (resolves via `SampleCode`, writes `sample_code`, stops writing deprecated duplicate `sample_name`), `v_sample`, `fn_semantic_sample_list`/`create`, `fn_semantic_sequencing_run_list`, `fn_semantic_alignment_result_list`, and `portal.sp_list_group_sample_names` (returns `SampleCode`); marks duplicate `sample_name` on `omics/SequencingRun` and `omics/AlignmentResult` deprecated without dropping it (consolidated via `scripts/migrate_sample_restricted_fields.py`; future drop gated by `scripts/drop_deprecated_sample_name_duplicates.py` requiring explicit owner approval).
- **`38_omics_storage_endpoint_hardening.sql` (PR-E QNAP S3-compatible endpoint hardening — HIPAA-aligned safeguards):** Extends existing `omics_clinical.storage_location` and `omics/StorageLocation` Meta class (no new `platform/*` classes) with `addressing_style`, `data_classification`, `require_client_side_encryption`, `key_provider_ref`, `credential_env_prefix`, `ca_bundle_env_var`, and `study_prefix_template`; adds DB CHECK constraints enforcing `https://` for `s3_compatible` endpoints, valid uppercase env-var name references only (never secret values), and fail-closed `require_client_side_encryption = TRUE` + non-empty `key_provider_ref` for `phi`-classified endpoints; and adds `omics_clinical.sp_storage_location_configure_hardening(...)` to configure and mirror hardening metadata cleanly into `"Meta"."ObjValues"`.
- **`39_omics_stored_object_reencryption.sql` (PR-F Legacy plaintext FASTQ re-encryption & supersession — HIPAA-aligned safeguards):** Extends existing `omics_clinical.stored_object`, `omics_clinical.stored_object_event`, and `omics/StoredObject` Meta class (no new `platform/*` classes) with `superseded_by_object_id`, `superseded_at_utc` (UTC), `key_provider_ref`, `status = 'SUPERSEDED'`, `event_kind = 'superseded'`, and idempotent SQL method `omics_clinical.sp_stored_object_mark_superseded(...)` requiring a verified encrypted replacement object before superseding a legacy plaintext record.
