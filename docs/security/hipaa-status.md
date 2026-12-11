# HIPAA implementation status

This page tracks the [HIPAA compliance plan](hipaa-compliance-plan.md) against the code. It was checked
against GoliathOmics `main` at `3470a80` (2026-12-11 UTC), pinning GoliathApp `9d57a03`, and GoliathApp `main` at `0a38c04` (2026-12-11 UTC). Update it in the same pull request that lands an item.

**Done** means the item's goal is met in code on `main`. **Partial** means part of it is in place; the gap is
named. **Missing** means no implementation was found.

!!! warning "Summary"
    Phase 0 (V1, V2, O0) and GoliathApp pin `9d57a03` (`cc0f9e0`, contract `1.1.0`) are active in GoliathOmics.
    Upstream on GoliathApp `main` (`0a38c04`), the `G2` scoping, `G5` `anyOf`/`$defs`, `G6` quiet-window reconciliation,
    and fresh-DB `G4` gaps are closed, alongside the OpenBao dynamic DB login cutover on the platform host and the
    Nov 23 org-scoping/RBAC security PRs (all upstream on GoliathApp `main` and awaiting the next Omics pin bump).
    Every Omics-specific phase (A–G), GoliathApp `G1`/`G3`, and formal testing/organizational sign-off remain incomplete
    or in draft. GoliathOmics is **not** ready for identifiable patient data. Use de-identified, synthetic (`TST-*`), or
    non-human bacterial data only.

## Phase 0 — verify and pin

| Item | Status | Evidence |
| --- | --- | --- |
| V1 Production worker credential source | Done | `4107b6a`: [storage credential sources table](../deploy-targets.md#storage-credential-sources-v1); `packages/methyldomain/methyl_domain/storage_secrets.py` raises a clear error for `authMode = "credential_ref"` until G2 lands. Consequence: S3 or Azure locations expanded from `cfg.storage_profile` fail closed until G2; `file`, `azure_key_vault`, `encrypted_file` and node-local `secrets.env` credentials keep working. |
| V2 RunPod enrollment on restart | Done | `4107b6a`: `scripts/provision_worker_node.sh` reports a refused single-use or expired enrollment with a pre-register hint, covered by `scripts/test_enroll_wait.sh`; [RunPod restart behavior](../operators/release.md#runpod-restart-behavior-v2). |
| O0 Pin GoliathApp `b76ee22` and fix compatibility | Done | `4107b6a` (PR #125): pin in `.goliath/goliathapp_portal_baseline.ref`; worker error codes `-1`, `-3`, `-6`; output policy test `workers/tests/test_action_catalog_output_policy.py`; `verify-full` in `deploy/targets/goliath-test.json` and `scripts/deploy_target.sh`; `GATEWAY_REQUIRE_ENTRA` removed from env examples. |

## Phase A — hygiene

| Item | Status | Evidence and gap |
| --- | --- | --- |
| O2 Verified database TLS everywhere | Partial | Deploy path defaults to `verify-full` (O0). `scripts/apply_domain_schema.sh` and `scripts/import_ena_public_samples.py` still default to `prefer`, `scripts/sync_cfg_profiles_and_action_catalog.py` to `require`; no script refuses weak modes. |
| O4 Worker output allow-list and code-only errors | Partial | The runner's catch-all now fails with a code and no detail text (O0). `stdout_tail` and `domainSample: Any` remain in `workers/methyl_worker/task_models/base.py`; `reject_reason` in `sample_archive.py` is still free text. |
| S2 TLS-only storage and gateway endpoints | Missing | `workers/methyl_worker/platform_env.py` defaults to `http://localhost:8080/v1`; `normalize_s3_endpoint_url` accepts `http://`. |
| O1 Gateway runs as `goliath_gateway` | Missing | `deploy/targets/goliath-test.json` has `gateway.db_login = "owner"`. |
| O3 CI security scanning | Missing | No `security.yml`, Dependabot config, CodeQL or SBOM in `.github/`. |
| O6 BAM locality as a tested control | Partial | BAMs are written to worker-local scratch and deleted after use; consumers are pinned with `require_previous_worker` (`packages/methylutils/methyl_utils/local_align.py`, `workers/tests/test_local_bam_pinning.py`). Missing: Python refusal of a scratch root on `/work`, archive refusal of BAM files, crash clean-up test; scratch directory names still include the sample ID. |

## Phase B — codes, classification, read audit, consent

| Item | Status | Evidence and gap |
| --- | --- | --- |
| O21 Relabel `Patients.Name` as "Patient Code" | Missing | No "Patient Code" label in the schema or Meta seeds. |
| O22 Validation of the patient code and `ExternalID` | Missing | — |
| O5 Coded IDs only | Missing | — |
| O24 Classify Omics fields and enable read audit | Missing | No Omics class sets `AuditReads` and no Omics field sets `Sensitivity`; reads of Omics data are not audited. |
| O13 Read audit with object IDs | Missing | Waits for O24 and GoliathApp G4. |
| O12 Consent and DUA tracking | Missing | No consent or DUA tables. |
| O23 Institution code attestation | Missing | — |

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

- **BAMs stay on the align worker's local disk** and are deleted after use (see O6 for the missing
  enforcement).
- **Platform controls that apply automatically** after O0 are listed in
  [GoliathApp inheritance](goliathapp-inheritance.md#which-security-controls-a-child-inherits).
