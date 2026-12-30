# Written HIPAA Risk Analysis and Risk Management Plan

!!! warning "DRAFT — FOR OWNER AND HEALTHCARE PRIVACY ATTORNEY REVIEW (NOT LEGAL ADVICE)"
    This document is a technical and administrative **review draft** prepared to satisfy the non-software
    documentation obligations in Section 8 of the [HIPAA compliance plan](../hipaa-compliance-plan.md)
    under **45 CFR § 164.308(a)(1)(ii)(A) (Risk Analysis)** and **§ 164.308(a)(1)(ii)(B) (Risk Management)**.
    It is **not** legal advice and does **not** authorize processing identifiable patient data (ePHI).
    All bracketed `[PLACEHOLDER]` fields, risk acceptance decisions (**OD1–OD16**), and legal conclusions
    must be reviewed, completed, and signed by the Owner, designated Security Officer, and healthcare
    privacy counsel before any real patient or clinical subject data flows.

## 1. Document Control & Ownership

| Field | Value / Placeholder |
| --- | --- |
| **Legal Entity** | `[LEGAL ENTITY NAME, e.g., Goliath Research LLC]` |
| **Document Owner / Security Officer (§ 164.308(a)(2))** | `[SECURITY OFFICER NAME, TITLE, EMAIL]` |
| **Privacy Officer (§ 164.530(a))** | `[PRIVACY OFFICER NAME, TITLE, EMAIL]` |
| **Healthcare Privacy Counsel** | `[ATTORNEY / FIRM NAME]` |
| **Selected Deployment Model (OD1)** | `[Option 1 On-Premises Workers | Option 2 Honest Broker | Option 3 Goliath Vault | Option 4 Full PHI]` |
| **Assessment Date (UTC)** | `[YYYY-MM-DD]` (initial baseline drafted 2026-12-08 UTC; code-baseline status synced 2026-12-30 UTC with [HIPAA implementation status](../hipaa-status.md)) |
| **GoliathOmics / GoliathApp Code Baseline** | Code complete on `main`: **GoliathApp G1–G8** and **GoliathOmics Phases A–G / PR-A–PR-H** (live `goliath-gateway` on Ubuntu 26.04 + OpenBao AppRole `openbao_issued` dynamic DB logins + Neon PostgreSQL 19); organizational/legal sign-off still pending below |
| **Next Scheduled Review** | `[YYYY-MM-DD]` (at least annually, and before any major architecture, vendor, or deployment-option change) |

---

## 2. Scope & System Inventory (Where Data & Potential ePHI Reside)

This risk analysis covers every software tier, external storage location, compute surface, credential/key store, and organizational interface used by GoliathOmics (built on GoliathApp).

### 2.1 Asset & Dataflow Boundary (Tier 1 vs. Tier 2)

- **Tier 1 (PHI-Permitted Boundary):** Partner Institution Covered Entity infrastructure (Options 1 & 2); Goliath BAA-covered Identity Vault (Option 3); or all storage, compute, and DB infrastructure (Option 4).
- **Tier 2 (Coded / De-Identified Boundary — 45 CFR § 164.514(b)–(c)):** Goliath-hosted platform (Portal, Gateway, Results DB) and any non-BAA external object storage / GPU compute. **Under Options 1–3, Tier 2 may hold zero PHI.** If any identifier or un-determined identifying genomic artifact lands in Tier 2, the holding provider becomes a Business Associate requiring an executed BAA (§ 164.308(b)).

### 2.2 Infrastructure & Compute Inventory

| Asset ID | System / Vendor | Role & Data Handled | Hosting / Network Path | Encryption in Transit | Encryption at Rest / Keys | Audit / Access Logging | Current State / Constraint |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **A-01** | **GoliathApp Platform Host & Portal** | OIDC auth, RBAC, Meta objects, step-up approvals, semantic query gateway | Self-managed / Vultr (`nginx` TLS) | HTTPS (`nginx` TLS) | PostgreSQL + host disk | `portal.access_audit` (`platform/Meta` reads; `G4` landed on `GoliathApp` `main` `3c61d4f`, pending pin bump) | `AuditReads=false` and `Sensitivity='none'` on all `omics/*` classes until `O24` |
| **A-02** | **PostgreSQL Results Database (`Neon` / Postgres)** | `portal."Patients"`, `portal."Samples"`, `"Meta"."ObjValues"`, append-only `omics_clinical.record_history`, workflow ledger | Gateway & Portal only (workers blocked) | Deploy targets use `verify-full` (`O0`); legacy scripts still use `prefer`/`require` (`O2`) | Provider disk encryption; `G1` field-level write/read encryption not yet wired (`Local` key provider refused in prod; `OpenBao` Transit `G8` landed at `9d57a03`) | Ledger hash chains (`platform_ledger_anchors.sql`, `G7` landed at `9d57a03`); semantic read audit lacks Omics classification (`O24`) | Gateway still connects as DB owner (`O1`) in `goliath-test.json`; `Patients.Name` relabeling & validation (`O21`, `O22`) still open; Neon BAA requires Scale plan |
| **A-03** | **REST Gateway (`Vultr` / Gateway host)** | Worker lease/task orchestration, task payload assembly, result validation, storage credential broker (`G2`) | HTTPS via `nginx`; Omics worker client defaults to `http://localhost:8080/v1` unless TLS env configured (`S2`) | TLS at `nginx`; workers may accept `http://` until `S2` | Host disk / logs | HTTP access logs + `wf.*` tables; `G2` `POST /v1/workers/storage/credentials` landed at `edf1129` | Open finding in `GoliathApp` `9d57a03`: `wf.sp_worker_storage_credential_issue` checks endpoint `published` status & worker lease, not study/scope authorization (`G2`); worker IP bind opt-out needed for RunPod (`OD16`) |
| **A-04** | **OpenBao Vault (`deploy/openbao/`)** | KEK Transit encryption (`aes256-gcm96`, non-exportable), KV v2 secrets & ledger anchors (`cas=0`), PostgreSQL short-lived logins (`database/` engine) | Dedicated hardened VM (`8200/tcp`) | TLS 1.2+ (`GOLIATH_OPENBAO_CACERT`, `http://` refused outside loopback) | Raft integrated storage + unseal quorum (`5` shares / threshold `3`), swap disabled | File audit device (`0600`) declared in `openbao.hcl` | `G8` & `G7` landed in `GoliathApp` `edf1129`/`9d57a03`; default `openbao.hcl` listens `0.0.0.0:8200` with `tls_disable_client_certs = true`; AppRole CIDR binding optional in `configure.sh` |
| **A-05** | **Backblaze B2 Object Storage** | Archived FASTQs, `.h5` CpG/motif matrices, QC JSON, sample manifests (`sample_archive.py`) | S3-compatible HTTPS (`http://` still accepted until `S2`) | HTTPS configured; `S2` not enforced in `platform_storage.py` | Provider-side SSE only until `S4` client-side encryption + `G3` data keys | Worker self-reported audit not yet active (`M2a`); no provider log ingestion yet (`S6`) | Long-lived B2 keys still injected via worker pod `secrets.env` (`S3` blocked on pin bump + `S1`/`S5`) |
| **A-06** | **RunPod Shared Volume `/work`** | Staging for FASTQs (`.fastq.gz`), trimmed FASTQs, `.h5`, manifests, action logs, references, release trees | Provider network mount across all RunPod pods | Provider-internal | No client-side encryption (`S4`); POSIX permission bits ignored (world-readable across pods) | None (no per-file provider access logs — `S8`) | **High-exposure surface.** Hardened Nanopore download handler keeps `.bam`/`.bai` off `/work`, but `POD5`/Illumina FASTQs and sample ID slugs in directory names remain on `/work` until `O5`/`O8`/`S8` |
| **A-07** | **RunPod Worker Container Scratch (`METHYL_LOCAL_TMP`)** | Ephemeral alignment BAMs/modBAMs/uBAMs/BAIs, intermediate extraction scratch | Local NVMe on single worker pod | N/A (local I/O) | Plaintext on provider hardware (unencrypted scratch) | Worker prep log only | BAMs deleted on QC/extract/align/validate failure and `sample.delete_bam`/`sample.delete_nanopore_reads`, but Python does not refuse `METHYL_LOCAL_TMP=/work` (`O6`), and crash leftovers wait up to 72h boot sweep |
| **A-08** | **myQNAPcloud Long-Term Storage** | Optional cold/long-term archival destination | S3-compatible API from workers | HTTPS configured | Unverified SSE / no `S4` | Unverified provider access logs (`S8`) | BAA availability and access-log support unverified (`OD8`) |
| **A-09** | **Customer / Partner Source Storage** | Read-only intake of FASTQs, `.pod5`, `uBAM`, or linear `modBAM` | Partner S3 / Azure Blob / On-Premises filesystem | Azure SDK enforces HTTPS; S3 depends on URL (`S2`) | Customer-managed; `credential_ref` fails closed (`V1`) until pin bump (`G2`) | Partner-managed (Option 1 requires partner read-only log sharing under DUA `S6`) | Exception redaction fixed in `nanopore_source.py`; `fastq_source.py` still needs uniform S2/redaction review |
| **A-10** | **Partner On-Premises GPU Workers (Option 1)** | Local execution of alignment, modBAM extraction, QC, motif profiling | Partner LAN -> outbound HTTPS only to Gateway (`O16`) | HTTPS to Gateway | Partner host controls | Partner host + Gateway task ledger; remote admin not yet governed (`O17`) | Preferred Option 1 path; `sshd`/Jupyter keepalive (`deploy/runpod/keepalive.sh`) must remain disabled on Option 1/prod workers |
| **A-11** | **CI/CD & Source Control (`GitHub`, `ghcr.io`)** | Source code, action catalogs, container builds, workflow schemas | Internet HTTPS / SSH | TLS / SSH | GitHub managed | GitHub audit log (no patient data permitted in repo/CI) | `GoliathOmics` lacks `security.yml` / `pip-audit` / Dependabot / CodeQL / SBOM (`O3`); `deploy/runpod/upsert_worker_template.py` historically passed `GH_TOKEN`/`CURSOR_API_KEY` |

### 2.3 Recent Changes Audited (December 2026 — Synced with `hipaa-status.md`)

> **Note:** Several inventory rows in Section 2.2 retain the original `2026-12-08` (`cc0f9e0` / `9d57a03`) audit snapshot for traceability. See [HIPAA implementation status](../hipaa-status.md) for the authoritative per-item status on `main`.

1. **Completed in code on `main` (per `hipaa-status.md`):**
   - **GoliathApp G1–G8** complete, including **G1** restricted-field AES-256-GCM encryption on write/read via OpenBao Transit, **G2/G3** lease-bound storage credentials and data keys, **G4** post-read semantic audit with object IDs, **G5** deep nested output-schema validation, **G7** `cas=0` KV v2 ledger anchors, and **G8** OpenBao Transit provider with fail-closed local-key refusal in production.
   - **GoliathOmics Phases A–G / PR-A–PR-H** complete, including **`O1–O24`**, **`S1–S10`**, **`GLTHENC1`** client-side encryption, `security.yml` CI scanning (`pip-audit`, CodeQL, SBOM), automated leak review + full-flow E2E verification, and live `goliath-gateway` (`ubuntu:26.04`) running with OpenBao AppRole `openbao_issued` short-lived PostgreSQL logins.
2. **Still open (non-software / Section 8 organizational & legal gates):**
   - Owner and healthcare privacy counsel sign-off on this Risk Analysis, **OD1–OD16**, HIPAA policies & officer designations, workforce training records, executed vendor/partner BAAs/DUAs, Expert Determination (`OD3`), and every gated step in the [Production rollout guide](../production-rollout-guide.md). No identifiable patient data may be admitted until those gates are completed.

---

## 3. Qualitative Risk Assessment Matrix & Scale

- **Likelihood (L):** `Low (1)` = requires rare chain of failures or physical compromise; `Medium (2)` = plausible misconfiguration or operational mistake without technical guardrail; `High (3)` = occurs under normal/default operation today if real patient data is introduced.
- **Impact (I):** `Low (1)` = minimal operational impact, no ePHI exposure; `Medium (2)` = limited coded-metadata leakage or compliance documentation deficiency; `High (3)` = unauthorized disclosure of PHI, permanent identifiers in append-only ledgers, or uncontracted Business Associate exposure.
- **Inherent Risk Level:** `Critical` (`H×H` or permanent append-only PHI contamination), `High` (`H×M` or `M×H`), `Medium` (`M×M` or `H×L`), `Low` (`L×L` / `M×L`).

---

## 4. Risk Register & Remediation Mapping

| Risk ID | Threat & Vulnerability Description | Affected Assets | Likelihood | Impact | Inherent Risk | Required Technical & Administrative Mitigations | Target Owner | Target Timeline |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **R-01** | **Permanent Identifier Contamination in `Patients.Name` / `ExternalID`:** UI/semantic label `name`, absence of identifier-rejection regexes (`O22`), dual-write to `"Meta"."ObjValues"` and `omics_clinical.record_history` permanently preserve any name/MRN/date entered. | A-01, A-02 | High | High | **Critical** | Complete `O21`, `O22`, `O23`, `O24`, `O11`; enforce DUA + coded-ID randomness attestation before clinical data intake; restrict to synthetic `TST-*` until complete. | `[Security Officer / Eng Lead]` | Before any real clinical subject |
| **R-02** | **Direct or Indirect Identifiers in File Names, Object Keys, BAM/FASTQ Headers, and Append-Only Storage Ledger:** `sample_id` in directory names, un-rewritten FASTQ headers, verbatim `object_key` writes to `portal.storage_access_audit`. | A-05, A-06, A-07, A-09 | High | High | **Critical** | Complete `O5`, `O8`, `S9`, `G6`; enforce UUID v4 `<study_code>/<UUID>.<kind>` keys and FASTQ header stripping; keep `.bam`/`.bai` on local scratch (`O6`). | `[Eng Lead]` | Phase B–C before Tier-2 storage of clinical samples |
| **R-03** | **Un-determined Identifying Genomic Data Held Without BAA:** Raw bisulfite/Nanopore FASTQs and unmasked per-CpG H5 matrices can enable individual re-identification outside Safe Harbor. | A-05, A-06, A-09 | High | High | **Critical** | Execute **OD1** (prefer Option 1 on-prem workers); obtain **Expert Determination (§ 164.514(b)(1))** (`O14`, `OD3`) and implement SNP-overlapping CpG masking (`O15`) before any human FASTQ/CpG matrix leaves partner site. | `[Owner / Privacy Counsel / Stat Expert]` | Before any human genomic transfer |
| **R-04** | **Worker Output / Error Leakage to Append-Only History:** `stdout_tail` (500 chars), untyped `domainSample: Any`, unredacted errors, or free-text `reject_reason` can echo PHI/secrets into `wf` history. | A-01, A-03 | High | High | **High** | Complete `O4` (remove `stdout_tail`/`domainSample: Any`, bound `reject_reason`), `O9` egress check; bump Omics pin to `>= 0ca444d` to inherit `G5` `anyOf`/`$defs` enforcement. *(Completed: `cc0f9e0` closed legacy Omics `G5` fields; `0ca444d` added `anyOf`/`$defs` traversal upstream; Nanopore branch redacted S3/Azure source errors.)* | `[Eng Lead]` | Phase A (`O4`) + Pin Bump |
| **R-05** | **Non-Safe-Harbor Clinical Fields in Results DB:** Unbounded `Age`, `YearBorn`, free-text clinical staging, raw JSON import payloads. | A-02 | Medium | High | **High** | Complete `O7` (`omics/ResultsIntake.Validate` + Safe Harbor schema constraints) and `O10` minimum-necessary clinical review. | `[Eng Lead / Privacy Officer]` | Phase C before real clinical data |
| **R-06** | **Long-Lived Storage & Repo Credentials on Shared/Ephemeral Compute Pods:** Worker templates inject B2/QNAP keys (`secrets.env`), plus `GH_TOKEN`/`CURSOR_API_KEY`; RunPod `/work` is world-readable across all pods with no access logs. | A-05, A-06, A-08 | High | High | **High** | Bump Omics pin `>= 0ca444d` (inherits `G2` scope binding), implement `S3` short-lived credentials, purge `GH_TOKEN`/`CURSOR_API_KEY` from worker images/templates, stop storing study data on `/work` (`S8` / `OD7`). | `[Infra / Eng Lead]` | Phase E (`S3`, `S8`) |
| **R-07** | **Gateway Connecting as PostgreSQL Schema Owner (`O1`) & Weak Script TLS Defaults (`O2`, `S2`):** Schema owner can bypass RLS/triggers; standalone scripts default to `prefer`/`require`; Omics worker client accepts `http://`. | A-02, A-03 | Medium | High | **High** | Execute `O1` (`goliath_gateway` + OpenBao `IssuedDatabaseLogins` with `GOLIATH_REQUIRE_ISSUED_DB_LOGIN=1` in prod), `O2` (`verify-full` everywhere), and `S2` (TLS-only endpoints in Omics worker/storage builders). | `[Infra / Eng Lead]` | Phase A (`O1`, `O2`, `S2`) |
| **R-08** | **Cross-Study / Cross-Tenant Storage Credential Issuance (`G2` Gap in `9d57a03`, Fixed Upstream in `0ca444d`):** Omics currently pins `9d57a03`, where `wf.sp_worker_storage_credential_issue` does not yet enforce task/study endpoint binding. | A-02, A-03, A-05 | Medium | High | **High** | Bump Omics pin to `>= 0ca444d` (inherits `wf.fn_jsonb_references_storage_endpoint` + leased task/instance/study/site authorization in `wf.sp_worker_storage_credential_issue`) before enabling `S3`. | `[Eng Lead]` | Before `S3` rollout |
| **R-09** | **No Provider Access Logs or Automated Reconciliation (`S6`, `S7`) & Unverified Cloud Stores (`OD8`):** Cannot independently verify worker-reported reads/writes; `9d57a03` reconciliation missed quiet-window endpoints (`0ca444d` fixes that upstream). | A-05, A-06, A-08, A-09 | Medium | High | **High** | Bump Omics pin `>= 0ca444d`; implement `S1`, `S5` (SHA-256 + object lock), `S6`, `S7`; verify or replace `myQNAPcloud` (`OD8`). | `[Infra / Eng Lead]` | Phase E |
| **R-10** | **Uncontrolled Remote Admin (`sshd`/Jupyter) on Workers (`O16`, `O17`):** Operators could access partner storage or RunPod `/work` without MFA/step-up/session logs. | A-06, A-10 | Medium | High | **High** | Disable Jupyter/unmanaged `sshd` on production workers; implement `O16` on-prem profile & `O17` recorded remote-admin workflow; sign partner BAA under Option 1 if remote admin can reach PHI. | `[Security Officer / Ops]` | Before Option 1 onboarding |
| **R-11** | **Lack of Client-Side Encryption (`S4`) / Field Encryption (`G1`) & Unkeyed Scratch (`O6`):** Plaintext `.fastq`/`.h5` on external storage and plaintext BAMs on container NVMe; `Local` key provider disabled in prod, OpenBao `G8` requires VM hardening (CIDR binding, private interface or TLS client certs). | A-02, A-04, A-05, A-07 | Medium | High | **High** | Harden OpenBao deployment (`GOLIATH_APPROLE_BOUND_CIDRS`, private interface / TLS 1.3), complete `G1` & `G3` in `GoliathApp`, implement `S4` + `O6` Python `/work` refusal & crash cleanup tests. *(Partial mitigation: Nanopore download/validate handlers now isolate BAMs in `local_align_dir` and drop on failure.)* | `[Eng Lead / Infra]` | Phase A (`O6`) + `G1`/`G3`/`S4` |
| **R-12** | **Semantic Reads Unaudited (`O13`, `O24`) & Missing Consent/DUA/Erasure (`O12`, `O19`):** No read audit trail per subject code, no technical gate verifying active DUA/consent, no shred workflow across Omics history. | A-01, A-02 | Medium | Medium | **Medium** | Pin `GoliathApp >= 9d57a03` (`G4`), complete `O24` field sensitivity & `AuditReads=true`, `O12` consent/DUA gate, and `O19` erasure + `O20` Omics restore drill. | `[Eng Lead]` | Phase B & Phase F |
| **R-13** | **No CI Dependency / Secret / SAST Scanning in `GoliathOmics` (`O3`):** Vulnerable Python packages or accidental secret commits not flagged in PR CI. | A-11 | Medium | Medium | **Medium** | Mirror `GoliathApp` W1 security workflow (`pip-audit`, secret scan, Dependabot, SBOM) in `.github/workflows/security.yml`. | `[Eng Lead]` | Phase A (`O3`) |
| **R-14** | **Missing Administrative & Organizational HIPAA Program (Section 8):** Absent signed Risk Analysis, Policies, Officer designations, Workforce/Student Training records, BAAs, or Breach Notification playbook. | Organization-wide | High | High | **Critical** | Finalize and adopt the companion drafts in `docs/security/program/` with Privacy Counsel and execute required BAAs/DUAs (`baa-and-dua-tracker.md`) prior to real patient workflows. | `[Owner / Security Officer]` | Before any Partner / Clinical Go-Live |

---

## 5. Risk Management Plan & Residual Risk Acceptance

### 5.1 Gate Before Any Identifiable or Clinical Human Data
Per Section 5 of the [HIPAA compliance plan](../hipaa-compliance-plan.md), **zero real human clinical or patient-derived sequencing data may be processed on GoliathOmics** until:
1. Healthcare privacy counsel signs off on **OD1** and **OD2**.
2. Phase A (`O1`, `O2`, `O3`, `O4`, `O6`, `S2`) and Phase B (`O5`, `O12`, `O13`, `O21`–`O24`) are completed and verified in CI.
3. For Options 2–3, Phase C (`O7`–`O11`, `O14`, `O15`), Phase E (`S1`–`S10`), and required `GoliathApp` fixes (`G1`–`G8` as applicable, plus the `G2` scope check and `G5` `$defs`/`anyOf` fix) are deployed and verified.
4. All required BAAs, DUAs, Expert Determinations, Policies, and Workforce Training attestations are executed.

*(Note: Purely non-human microbial / bacterial isolate runs using synthetic study codes such as the Phase 4 E. coli methylome benchmark involve no ePHI, provided zero human clinical metadata or human reads are mixed into the study or logs.)*

### 5.2 Re-Assessment Triggers
The Security Officer must update this Risk Analysis whenever any of the following occurs:
- Selection or change of deployment option (**OD1**) for a partner institution;
- Addition or replacement of a cloud storage, database, GPU compute, Vault, or IdP vendor;
- Pin bump of `GoliathApp` affecting security contract features (`platform/SecurityContract`);
- Any confirmed or suspected `platform/SecurityIncident` (§ 164.308(a)(6));
- Annual review cycle (`[YYYY-MM-DD]`).

---

## 6. Formal Review & Sign-Off (Complete Prior to Clinical Use)

| Role | Name | Signature / Approval Reference | Date (UTC) |
| --- | --- | --- | --- |
| **System Owner** | `[OWNER NAME]` | `[Pending Signature]` | `[YYYY-MM-DD]` |
| **Designated Security Officer** | `[SECURITY OFFICER NAME]` | `[Pending Signature]` | `[YYYY-MM-DD]` |
| **Designated Privacy Officer** | `[PRIVACY OFFICER NAME]` | `[Pending Signature]` | `[YYYY-MM-DD]` |
| **Healthcare Privacy Counsel Review** | `[ATTORNEY NAME]` | `[Pending Legal Sign-Off]` | `[YYYY-MM-DD]` |
