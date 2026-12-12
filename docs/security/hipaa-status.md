# HIPAA implementation status

This page tracks the [HIPAA compliance plan](hipaa-compliance-plan.md) against the code. It was updated
for Phase B completion (2026-12-12 UTC) on top of GoliathOmics `main` (`99ca45f`), pinning GoliathApp `9d57a03` (upstream GoliathApp `main` at `88d788a` now includes G1–G8). Update it in the same pull request that lands an item.

**Done** means the item's goal is met in code on `main`. **Partial** means part of it is in place; the gap is
named. **Missing** means no implementation was found.

!!! warning "Summary"
    Phase 0 (V1, V2, O0), **Phase A (O2, O4, S2, O1, O3, O6)**, and **Phase B (O21, O22, O5, O24, O13, O12, O23)** are implemented in GoliathOmics (pinning GoliathApp `9d57a03`, contract `1.1.0`).
    Upstream on GoliathApp `main` (`88d788a`), all foundation prerequisites (`G1`–`G8`) are merged and await the next Omics pin bump.
    Omics-specific Phases C–G and formal testing/organizational sign-off remain incomplete or in draft. GoliathOmics is **not** ready for identifiable patient data. Use de-identified, synthetic (`TST-*`), or non-human bacterial data only.

## Phase 0 — verify and pin

| Item | Status | Evidence |
| --- | --- | --- |
| V1 Production worker credential source | Done | `4107b6a`: [storage credential sources table](../deploy-targets.md#storage-credential-sources-v1); `packages/methyldomain/methyl_domain/storage_secrets.py` raises a clear error for `authMode = "credential_ref"` until G2 lands. Consequence: S3 or Azure locations expanded from `cfg.storage_profile` fail closed until G2; `file`, `azure_key_vault`, `encrypted_file` and node-local `secrets.env` credentials keep working. |
| V2 RunPod enrollment on restart | Done | `4107b6a`: `scripts/provision_worker_node.sh` reports a refused single-use or expired enrollment with a pre-register hint, covered by `scripts/test_enroll_wait.sh`; [RunPod restart behavior](../operators/release.md#runpod-restart-behavior-v2). |
| O0 Pin GoliathApp `b76ee22` and fix compatibility | Done | `4107b6a` (PR #125): pin in `.goliath/goliathapp_portal_baseline.ref`; worker error codes `-1`, `-3`, `-6`; output policy test `workers/tests/test_action_catalog_output_policy.py`; `verify-full` in `deploy/targets/goliath-test.json` and `scripts/deploy_target.sh`; `GATEWAY_REQUIRE_ENTRA` removed from env examples. |

## Phase A — hygiene

| Item | Status | Evidence and gap |
| --- | --- | --- |
| O2 Verified database TLS everywhere | Done | All DB scripts (`scripts/apply_domain_schema.sh`, `scripts/import_ena_public_samples.py`, `scripts/sync_cfg_profiles_and_action_catalog.py`, `scripts/deploy_target.sh`, `scripts/deploy_process_pack_catalog.sh`, `workflow_engine/sql_pg/deploy_test_bed.sh`, `workflow_engine/sql_pg/seed_action_catalog.py`) default to `PGSSLMODE=verify-full`, refuse `disable`/`allow`/`prefer`/`require`, and pass `PGSSLROOTCERT`. `deploy/targets/target.schema.json` restricts `database.sslmode` to `verify-full`/`verify-ca`. Covered by `tests/test_db_tls_policy.py` and `scripts/test_deploy_target.sh`. |
| O4 Worker output allow-list and code-only errors | Done | Removed `stdout_tail` from `ActionOutputBase` and all golden fixtures; replaced `domainSample: Any` with closed `MethylSampleRef` (`extra="forbid"`); bounded all string fields in `workers/methyl_worker/task_models/`; converted `reject_reason` to closed `SampleRejectReason` Literal enum; regenerated `schemas/actions/catalog.json` and `schemas/tasks/*.schema.json`. Covered by recursive closure check in `workers/tests/test_output_closure.py`. |
| S2 TLS-only storage and gateway endpoints | Done | Added `validate_tls_endpoint_url()` in `packages/methyldomain/methyl_domain/platform_storage.py` (refuses `http://` except loopback when `GOLIATH_ALLOW_INSECURE_LOOPBACK_API=1`); `workers/methyl_worker/platform_env.py` defaults to `https://localhost:8080/v1`; `workers/methyl_worker/client.py` enforces hostname + cert verification; `workers/methyl_worker/cloud_transfer.py` enforces verified TLS on S3 and Azure Blob clients. Covered by `workers/tests/test_platform_env.py`, `test_client.py`, `test_cloud_transfer.py`. |
| O1 Gateway runs as `goliath_gateway` | Done | `deploy/targets/goliath-test.json` and `goliath-test.example.json` use `gateway.db_login = "gateway_role"`; `deploy/targets/target.schema.json` adds `real_data`; `scripts/deploy_target.sh` validates `gateway.db_login` and refuses `owner` or silent fallback when `real_data=true`. Verified zero runtime DDL in gateway/ops code. Covered by `tests/test_gateway_db_login_policy.py` and `scripts/test_deploy_target.sh`. |
| O3 CI security scanning | Done | Added `.github/workflows/security.yml` (`pip-audit` via `scripts/ci/security_audit.py` + CodeQL), `.github/dependabot.yml`, `.github/security-exceptions.json`, and CycloneDX SBOM generation in `release.yml`, `release-assemble.yml`, and `goliath-worker-image.yml`. Covered by `tests/test_security_audit.py`. *Non-code repo setting:* enable GitHub Secret Scanning Push Protection in GitHub repository settings. |
| O6 BAM locality as a tested control | Done | `packages/methylutils/methyl_utils/local_align.py` refuses scratch roots (and symlinks) resolving onto the shared `/work` mount and adds `sweep_boot_local_align()` for crash clean-up; `scripts/check_local_scratch.sh` refuses `METHYL_LOCAL_STALE_HOURS=0` on `GOLIATH_REAL_DATA_TARGET=1` and sweeps fresh orphaned BAMs on boot; `workers/methyl_worker/sample_archive.py` refuses to archive/upload `.bam`/`.bai`/`.cram`/`.crai`/`.sam` files. Covered by `workers/tests/test_bam_locality.py`, `workers/tests/test_local_bam_pinning.py`, and `scripts/test_local_scratch.sh`. *(Scratch directory code-only naming follows O5.)* |

## Phase B — codes, classification, read audit, consent

| Item | Status | Evidence and gap |
| --- | --- | --- |
| O21 Relabel `Patients.Name` as "Patient Code" | Done | Relabeled `omics/Patient.name` in `src/goliath_omics/seed/meta_classes.py`, `src/goliath_omics/semantic/models.py` (`PatientRow`, `PatientWritePayload`, `PatientUpdatePayload`), `src/goliath_omics/semantic/catalog.py`, `schemas/semantic/catalog.json`, `database/schema/23_omics_field_sensitivity_and_audit.sql`, and `docs/operators/ena-public-samples.md`. Stored column/key stays `Name`/`name` for backward compatibility. Covered by `tests/test_omics_consent_dua.py`. |
| O22 Validation of the patient code and `ExternalID` | Done | Added `omics/IdentifierCodePolicy` (method `Validate` -> `omics_clinical.fn_validate_identifier_code`), typed `omics/Institution` fields (`patient_code_pattern`, `patient_code_min_length`, `patient_code_max_length`, `external_id_purpose`), rejection log `omics_clinical.identifier_code_rejection_log` (records `rule_hit` only, never raw value), and `omics_clinical.fn_audit_existing_patient_codes()` in `database/schema/24_omics_identifier_code_policy.sql`; wired into `fn_semantic_patient_create`, `fn_semantic_patient_update`, `sp_meta_mirror_patient` (`Label` set from validated code only), and `scripts/import_ena_public_samples.py`. Covered by `tests/test_coded_ids.py` and `tests/test_omics_consent_dua.py`. |
| O5 Coded IDs only | Done | Added `packages/methyldomain/methyl_domain/coded_ids.py` (`validate_sample_code`, `validate_storage_object_key`, `generate_coded_id`); wired into `sample_prep_planner.py`, `local_align.py` (closing Phase A O6 scratch-naming follow-up), `giraffe_runner.py`, `methylgrapher_wgbs_runner.py`, `sample_archive.py`, `WorkflowRestClient.report_storage_access_audit()` (`POST /v1/workers/storage/audit`), and all task models taking `sampleId` (`CodedSampleId` in `workers/methyl_worker/task_models/`). Regenerated `schemas/actions/catalog.json`. Covered by `tests/test_coded_ids.py`. |
| O24 Classify Omics fields and enable read audit | Done | Added `database/schema/23_omics_field_sensitivity_and_audit.sql` and `CLINICAL_FIELD_SENSITIVITY` / `READ_AUDITED_CLASSES` in `src/goliath_omics/seed/meta_classes.py`: sets `"Meta"."Fields"."Sensitivity" = 'sensitive'` (never `'restricted'`, Guardrail 10) on `omics/Patient` (`name`, `external_id`, `year_born`, `sex`, `race`, `ethnicity`) and `omics/Sample` (`sample_name`, `age`, `bmi`, `stage`), and `"Meta"."Classes"."AuditReads" = true` on `omics/Patient` and `omics/Sample`. Covered by `tests/test_omics_consent_dua.py`. |
| O13 Read audit with object IDs | Done | Bound `portal.semantic_entity.audit_object_id_key` (`patient_id` for `omics.patient`, `sample_id` for `omics.sample`) in `database/schema/23_omics_field_sensitivity_and_audit.sql` and `src/goliath_omics/seed/semantic_catalog.py` so GoliathApp G4 (`portal.sp_run_semantic_request`) populates `portal.access_audit.object_ids` on every clinical semantic read. Covered by `tests/test_omics_consent_dua.py`. |
| O12 Consent and DUA tracking | Done | Added `database/schema/25_omics_consent_and_dua.sql` registering `omics/DataUseAgreement` (`Create`, `Expire`), `omics/ConsentAttestation` (`Record`, `Withdraw` -> opens O19 `erasure_request`), and `omics/Study.CheckAuthorization` (`fn_study_check_authorization` / `sp_study_assert_authorized`); wired `assert_study_authorized` into `workflow_engine/ops/study_start_queue.py` and documented in `docs/operators/start-sample-prep.md`. Covered by `tests/test_omics_consent_dua.py`. *Non-code step:* schedule `sp_dua_expire_due()` and execute partner DUAs (Section 8). |
| O23 Institution code attestation | Done | Added `omics/InstitutionCodeAttestation` (`Attest`, `Withdraw` -> opens review, `ExpireDue`) and `fn_institution_has_active_code_attestation` in `database/schema/24_omics_identifier_code_policy.sql`; `fn_semantic_patient_create` and `fn_semantic_patient_update` refuse unattested institutions with distinct error `institution_code_attestation_required`. Covered by `tests/test_omics_consent_dua.py`. *Non-code step:* collect signed partner attestations and schedule `sp_institution_code_attestation_expire_due()`. |

## Phase C — de-identification and results tier

| Item | Status | Evidence and gap |
| --- | --- | --- |
| O10 Minimum-necessary review | Missing | — |
| O7 Results-tier constraints and intake validator | Missing | — |
| O14 File kinds and determination record | Missing | No Expert Determination record. |
| O8 FASTQ and derived-file preparation (UUID names, header rewrite) | Missing | FASTQs are not renamed to random UUIDs and read headers are not rewritten in code. |
| O9 Egress check | Missing | — |
| O15 SNP-overlapping CpGs | Missing | — |
| O11 History clean-up and field encryption | Missing | Encryption part waits for G1. |
| De-identification / honest broker (Option 2) | Missing | Depends on O5, O8 and O14. |

## Phases D–G

| Item | Status | Evidence and gap |
| --- | --- | --- |
| O16 On-prem worker profile | Missing | — |
| O17 Remote-admin sessions | Missing | — |
| OD16 RunPod IP-bind opt-out | Documented | [Worker IP binding](../deploy-targets.md#worker-ip-binding-w18) describes the audited, step-up-protected opt-out for the `goliath` pool. Whether the opt-out is recorded on a given database is an operator step and is not checked here. |
| S1–S10 External storage workstream | Missing | No storage inventory Meta, brokered access, client-side encryption, provider log ingestion, reconciliation, content scan or retention jobs. The Omics worker does not report to `portal.storage_access_audit`. |
| O19 Erasure | Missing | — |
| O20 Restore drill (Omics) | Missing | GoliathApp `platform/RestoreDrill` is available. |
| O18 Identity vault (Option 3) | Missing | Waits for G1 and G8. |

## GoliathApp prerequisites (G1–G8)

Generic GoliathApp work, changed only in GoliathApp. Checked against GoliathOmics pin `9d57a03` (`cc0f9e0`) and GoliathApp `main` at `0a38c04` (which includes the `0ca444d` fixes plus the OpenBao dynamic DB login cutover on the platform host and the Nov 23 org-scoping/RBAC security PRs merged upstream; none of the post-`9d57a03` commits are active in GoliathOmics until the pin bumps).

| Item | Status on `GoliathApp` `main` (`0a38c04`) | Omics Pin Status (`9d57a03`) | Evidence and remaining gap |
| --- | --- | --- | --- |
| G1 Encrypt `restricted` fields on write, decrypt on authorized read | Missing | Missing | `field-encryption.ts` and `goliath_app/security/envelope.py` exist, and `G8` added `portal.sp_session_data_keys_for_rewrap`, but live Meta write/read paths still do not call them; the trigger only rejects plaintext. |
| G2 Storage grant issuer for `credential_ref` | **Done** | Partial (`9d57a03`) | `edf1129` added `POST /v1/workers/storage/credentials`, `wf.sp_worker_storage_credential_issue`, and `storage_expand.py` `credential_ref` emission; `0ca444d` added endpoint scope binding (`wf.fn_jsonb_references_storage_endpoint` + leased task/instance/study/site checks). Omics still fails closed (`V1`) until `S1`/`S3` land. |
| G3 `storage_object` data keys and lease-bound key release | Missing | Missing | Waits for `G1` write/read wiring and lease-scoped object-key API. |
| G4 Object IDs in the semantic read audit | **Done** | **Done** (`0ca444d` fixes fresh-DB sync) | `3c61d4f` updated `sp_run_semantic_request` to audit post-read with sorted distinct `object_ids`, `row_count`, and `unidentified_row_count`; `0ca444d` added single-pass fresh-DB Meta field sync for `audit_object_id_key`. |
| G5 Nested output-schema checks | **Done** | Partial (`9d57a03`) | `3c61d4f` checked nested `properties` and `items` (and Omics `cc0f9e0` closed all 10 legacy nested Omics schema violations); `0ca444d` closed JSON Schema `anyOf`/`oneOf`/`allOf`/`$defs`/`$ref` in `output_schema_policy.py` and `wf.fn_validate_output_node` (picked up at next pin bump). |
| G6 Bounded, permission-checked storage ledger | **Partial** | Partial (`9d57a03`) | `edf1129` added `credential_issue` ledger enforcement on issuance and `portal.fn_storage_credential_reconciliation`; `0ca444d` closed quiet-window reconciliation blind spots. **Remaining gap:** `object_key` bounding and non-self-reported worker access ingestion remain open until `S6`/`S7`. |
| G7 External anchor writer | **Done** | **Done** (`9d57a03`) | `edf1129` added `goliath-vault anchor` and `verify-anchors` writing create-only (`cas=0`) KV v2 anchors in OpenBao under separate writer/verifier policies. |
| G8 Non-Azure production `KeyProvider` | **Done** | **Done** (`9d57a03`) | `edf1129` + `9d57a03` added OpenBao Transit `aes256-gcm96`, `portal.key_provider_kind` + DB production trigger, and OpenBao 2.7 runbook/systemd template (plus `8581806` for gateway storage secrets). |

## Non-Software HIPAA Compliance Program (Section 8)

Full HIPAA compliance requires organizational and legal controls alongside software technical safeguards:

| Requirement (45 CFR) | Status | Review Draft & Remaining Action |
| --- | --- | --- |
| Written Risk Analysis & Risk Management Plan (§ 164.308(a)(1)) | **Draft for Review** | [Risk analysis & management](program/risk-analysis-and-management.md) — complete `[PLACEHOLDER]`s, finalize OD1–OD16, and sign before real patient data flows. |
| Policies, Procedures, Officer Designations & 6-Year Retention (§ 164.316) | **Draft for Review** | [HIPAA policies & procedures](program/hipaa-policies-and-procedures.md) — designees for Security/Privacy Officers, sanctions, breach notification (60-day rule), contingency/restore drills, disposal, and de-identification. |
| Workforce Security Awareness & Training Program (§ 164.308(a)(5)) | **Draft for Review** | [Workforce training & attestation](program/workforce-training-and-attestation.md) — includes employees, contractors, and students/collaborators; collect signed attestations prior to credential issuance. |
| Business Associate Agreements (BAAs) & Study DUAs (§ 164.308(b), § 164.502(e)) | **Draft / Tracked** | [BAA & DUA tracker](program/baa-and-dua-tracker.md) — obtain healthcare privacy counsel sign-off (`OD2`), execute required vendor/partner BAAs and study DUAs with coded-ID attestations (`O23`) & Expert Determination (`OD3`). |

## Already true without new work

- **BAMs stay on the align worker's local disk**, are refused on `/work` and in archive/upload paths, and are cleaned up on boot after crashes (O6).
- **Platform controls that apply automatically** after O0 are listed in
  [GoliathApp inheritance](goliathapp-inheritance.md#which-security-controls-a-child-inherits).
