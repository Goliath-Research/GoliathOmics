# HIPAA compliance plan

**Status:** plan and implementation brief. Nothing in GoliathOmics on this page is implemented yet unless
the *Current state* section says so.
**Written:** 2026-12-07 (UTC). Re-based the same day against GoliathOmics `main` at `33cf162` and
GoliathApp `main` at `b76ee22` (`b76ee22228e5bec08be05630d7827dd23747c27f`). Every citation below was
re-checked against those commits.

GoliathOmics processes genomic samples for partner institutions that are HIPAA covered entities. This
plan says how GoliathOmics can do that compliantly, **at the lowest cost**: the preferred deployment
options keep PHI at the partner, so GoliathOmics' storage, database and compute vendors never hold PHI
and need no business associate agreement (BAA). It covers the deployment options, the data rules that
make them hold, and an ordered implementation plan ([section 7](#7-implementation-plan)) written so a
coding agent can execute it item by item without other context.

**It builds on, and does not repeat, the parent plan:**
[GoliathApp enterprise security groundwork plan](https://github.com/Goliath-Research/GoliathApp/blob/b76ee22/docs/security/enterprise-security-groundwork-plan.md).
GoliathApp implemented its items **W1–W19** in `322e95d`, `26831cc`, `e2d640f` and `23c13e0`, fixed them in
`c43448d` (PR #153) and documented them in `4f7ee57` and `b76ee22` (all 2026-12-07). Section 1.1 says what is
complete and what is partial. When this plan was written GoliathOmics pinned GoliathApp `cf754c5`; work item
O0 (`4107b6a`, PR #125, 2026-12-08 UTC) moved the pin to `b76ee22`, so those items are now active in
GoliathOmics. **Current per-item status is tracked in [HIPAA implementation status](hipaa-status.md).** Parent decision numbers are **D1–D9**; this
page's are **OD1–OD16**. Work that must happen in GoliathApp first is listed separately as **G1–G8**
([section 7.3](#73-goliathapp-prerequisites-g1g8-david-in-goliathapp)).

!!! note "Confirmed facts (owner, 2026-12-07)"
    - **BAMs are temporary and never leave the align worker's internal SSD.** They are deleted at the end
      of the sample (section 1.4, O6).
    - **FASTQs are the only persisted raw artifact**, and are renamed to randomly generated UUIDs
      (section 3.2, O8).
    - **Workers on partner-institution servers using the partner's storage are the preferred path**
      (Option 1).
    - **If a partner sends FASTQs to Goliath, that relies on an Expert Determination** (Option 2, O14).
    - **What Goliath stores goes to cloud stores** (Neon or similar managed PostgreSQL, an object store such
      as Azure Blob or an S3-compatible bucket). Those stores need no BAA **only because the data is
      de-identified**. Encryption does not remove the BAA requirement (section 2). Goliath creates no Azure
      resources.
    - **"Patient Name" (`portal."Patients"."Name"`) holds the institution-assigned patient code, never a
      person's name** (O21–O23).

## 1. Current state

### 1.1 What GoliathOmics inherits (after O0)

Today GoliathOmics inherits the parent's base controls (OIDC with PKCE, layered RBAC, session timeouts,
hash-chained append-only ledgers, electronic signatures, worker enrollment and session tokens, workers
never connecting to PostgreSQL) at pin `cf754c5`. Omics adds `omics.clinical.read` /
`omics.clinical.write` permissions on its semantic methods (`src/goliath_omics/semantic/catalog.py:296-491`)
and its own append-only clinical history ledger (`database/schema/20_omics_clinical_record_history.sql`).

Once O0 pins GoliathApp `b76ee22` or later, GoliathOmics also gets the following. "Partial" means the
parent plan calls it implemented but the code does less; Omics must not rely on the missing part.

| Capability | GoliathApp object (file) | Status for Omics |
|---|---|---|
| CI dependency audit (W1) | `.github/workflows/security.yml`, `scripts/ci/security_audit.py`, `.github/security-exceptions.json`, `.github/dependabot.yml` | Partial: pip-audit, `npm audit --omit=dev`, Dependabot. No CodeQL, no SBOM |
| Security headers, verified DB TLS, HTTPS worker client (W2–W4) | `apps/platform-host/src/server/http/security-headers.ts`, `.../product/pg-tls.ts`, `goliath_worker/platform_env.py` | Complete for the platform host and `goliath_worker`. **The Omics worker has its own client** (`workers/methyl_worker/platform_env.py:60`, default `http://`) and is not covered |
| `GATEWAY_REQUIRE_ENTRA` removed (W5) | `workflow_engine/rest/auth.py:61-67` | Complete: the gateway refuses to start if it is truthy |
| MFA assurance, step-up (W6, W7) | `platform_mfa_assurance.sql`, `platform_step_up_auth.sql`, `src/server/auth/assurance.ts` | Complete (parent D2, policy choice, is open) |
| Class read audit (W8) | `"Meta"."Classes"."AuditReads"`, `portal.access_audit` (`platform_access_audit.sql`) | Complete for `sp_session_meta_obj_get/list/history`. For `sp_run_semantic_request` it logs **no object IDs** (`object_ids = '{}'`, `platform_access_audit.sql:577`) |
| Field classification | `"Meta"."Fields"."Sensitivity"` (`none`, `internal`, `sensitive`, `restricted`); setter `portal.sp_session_set_field_sensitivity` | Only `restricted` changes behaviour. `internal` and `sensitive` are labels |
| Storage access ledger | `portal.storage_access_audit`, `wf.sp_worker_record_storage_access`, `POST /v1/workers/storage/audit`, `portal.sp_session_storage_access_record` | Partial: **self-reported** by workers and portal sessions; not mandatory, no lease check, no provider-log reconciliation; `object_key` stored verbatim and unbounded |
| Break-glass (W9) | `platform/BreakGlassGrant` (`platform_break_glass.sql`) | Complete |
| Incidents and breach deadlines (W10) | `platform/SecurityIncident`, `portal.sp_session_incident_*`, `portal_breach_notification_days` = 60 | Complete |
| Key providers (W11) | `platform/KeyProvider`, `portal.data_key` (`platform_key_management.sql`) | Partial: `provider_kind IN ('local','azure_key_vault')`, `purpose IN ('meta_field','credential','blind_index')` (`:24-29`). `LocalKeyProvider` is refused in production and Azure is excluded (parent D5 open), so **no production key provider exists** (G8) |
| Restricted-field encryption (W12) | Ciphertext trigger on `"Meta"."ObjValues"` (`platform_key_management.sql:194-254`), `portal.restricted_blind_index` | Partial: the database refuses plaintext, but **no write or read path encrypts or decrypts** (helpers in `src/server/crypto/field-encryption.ts` and `goliath_app/security/envelope.py` are called only by tests). Marking a field `restricted` today makes every write to it fail (G1) |
| Secret-free task payloads (W13) | `workflow_engine/cfg/storage_expand.py` | Partial: concrete keys are stripped and replaced with `{"authMode": "credential_ref", "auditRequired": true}`, but **nothing issues a scoped credential or presigned URL** for a `credential_ref` (G2) |
| Retention and crypto-shredding (W14) | `portal.sp_session_purge_expired_objects`, `portal.sp_session_shred_subject`, `portal.shred_ledger`, `portal.sp_replay_shred_ledger()` | Complete. `ShredSubject` destroys `portal.data_key` rows for a `subject_ref`; it deletes no data |
| Ledger anchors (W15) | `portal.ledger_anchor`, `portal.sp_session_ledger_anchor_*` | Partial: checkpoints are stored in the same database; `external_receipt` is supplied by the operator; no code writes to WORM storage, a timestamp authority or git. Since `c43448d` the procs are schema-owner only (revoked from `goliath_portal` and `PUBLIC`) and the portal has no anchor action: anchoring is an operator task (G7) |
| Sanitized errors (W16) | `wf.error_code_catalog`, `wf.fn_sanitize_worker_error` in `wf.sp_worker_fail_task`, `gateway.py` `sanitize_fail_task_message` | Complete but permissive: detail text ≤160 chars matching `^[A-Za-z0-9 _.:/=\-,()#]+$` still admits names and dates. **Unregistered error codes are rejected** |
| Closed outputs (W17) | `goliath_app/actions/output_schema_policy.py` (run by `goliath-export-action-schemas --check`), `wf.fn_validate_worker_output_json` at submit | Partial: checks top-level keys and top-level `type: string` bounds only; nested objects, `anyOf`/optional strings and untyped (`Any`) fields pass |
| Worker binding (W18) | `auth.py:198-212`, `portal.sp_session_set_cluster_ip_bind_opt_out`, `wf.sp_worker_enroll` | Complete. **IP bind is on by default and fails closed** without `allowed_source_cidrs`; enrollments are single-use and expire after 24 hours |
| Backup and restore (W19) | `docs/security/backup-and-restore-runbook.md`, `platform/RestoreDrill`, `scripts/ci/restore_drill_verify.py` | Complete. Runbook step 5 is the child-app hook |

### 1.2 Omics-specific state

| Area | What the code shows | Gap |
|------|---------------------|-----|
| Patient code and identifiers | `portal."Patients"` holds `Name` (NOT NULL, `varchar(50)`), `Sex`, `YearBorn`, `Race`, `Ethnicity`, `ExternalID` (`varchar(64)`) in plaintext (`database/schema/01_portal_clinical_schema.sql:119-129`). Per the owner, **`Name` never holds a person's name: it holds the institution-assigned patient code.** Nothing in the code says so: the Meta field and the semantic attribute are both labelled `name` (`src/goliath_omics/seed/meta_classes.py:95-115`, `src/goliath_omics/semantic/catalog.py:81`), the value also becomes the object's `Label` (`database/schema/11_omics_meta_semantic_writes.sql:120`), and create and update accept any text (`11_omics_meta_semantic_writes.sql:384-445`). The only documented use of `ExternalID` is the public-archive donor accession for ENA imports (`docs/operators/ena-public-samples.md:12`); for partner data it is undocumented. `portal."Samples"` holds `Age` (no 90+ cap), `Height`, `Weight`, `BMI`, `Stage` and a plain foreign key `PatientID` (`:176-189`, FK at `database/schema/03_legacy_cross_schema_fks.sql:263`). Import staging keeps raw rows in `portal."SampleImportRow"."RawJson"` / `"CanonicalJson"` (`01_portal_clinical_schema.sql:161-174`). A per-disease field contract table exists (`portal."DiseaseFieldContract"`, `:42`). | The `name` label invites real names and nothing rejects one or an MRN, SSN, phone number or date; `ExternalID` purpose undocumented; no attestation that codes are random; no Safe Harbor constraints; no minimum-necessary review. |
| Permanent history | `omics_clinical.record_history` copies whole rows (`to_jsonb(OLD)` / `to_jsonb(NEW)`) of `Patients`, `Samples` and the other clinical tables on every change, plus a baseline of every existing row (`20_omics_clinical_record_history.sql:33-34,76-79,119-122,157-159`). The Meta cutover flags and one-time backfill copy clinical rows into `"Meta"."ObjValues"` (`database/schema/10_omics_meta_clinical_classes.sql:9-24`, `database/schema/12_omics_meta_backfill_api.sql:1`), whose history is append-only. | Any identifier written now stays readable in two append-only histories. |
| Identifiers in genomic files | `sampleId` is any non-empty string from an explicit list or cohort CSV (`packages/methylvalidation/methyl_validation/sample_prep_planner.py:310-316`). It becomes the sample directory (`/work/samples/{sample_id}`, `workers/methyl_worker/giraffe_runner.py:335`), the worker scratch directory name (`packages/methylutils/methyl_utils/local_align.py:37-41`), the BAM read group and sample (`giraffe_runner.py:114-122`, `workers/methyl_worker/methylgrapher_wgbs_runner.py:1452-1463`) and the archive manifest (`workers/methyl_worker/sample_archive.py:364-378`). FASTQ file names and read headers are passed through unchanged. | No coded-ID rule, no file renaming, no header rewrite. |
| Worker outputs | Pydantic models with `extra="forbid"`, but every output carries free-text `stdout_tail` (last 500 characters of tool output) and `domainSample: Any` (`workers/methyl_worker/task_models/base.py:12-30`, `workers/methyl_worker/collectors.py:86,100,392,441`). Failures send `str(exc)` on three paths (`workers/methyl_worker/runner.py:241-272`). Action logs are appended under the sample directory (`workers/methyl_worker/action_run_log.py:74-76,106-131`). | No output allow-list, no egress check; unsanitized errors reach append-only run history. GoliathApp W16/W17 check only top-level fields and reject unregistered codes (O0, O4). |
| Database login | The `goliath-test` profile sets `gateway.db_login` to `owner` (`deploy/targets/goliath-test.json:22`); `scripts/deploy_target.sh:442-473` then logs the gateway in as the database owner. The stated reason is that the gateway needs DDL (`docs/deploy-targets.md:64`). | Gateway is not least privilege. |
| Database TLS | The profile uses `sslmode` `require` (`deploy/targets/goliath-test.json:57`); `scripts/deploy_target.sh:417,919` defaults to `require` and passes it to the gateway. `scripts/apply_domain_schema.sh:27` and `scripts/import_ena_public_samples.py:56` default to `prefer`; `scripts/sync_cfg_profiles_and_action_catalog.py:74-78` falls back to `prefer`. CI already runs PostgreSQL with TLS and `verify-full` (`.github/workflows/pr.yml:250-251`). | No certificate verification outside CI. |
| Clinical reads | Semantic list methods check `omics.clinical.read` (`catalog.py:296-407`) but nothing records who read which subject or sample. | Needs O24 and O13 (GoliathApp W8 after O0; semantic reads carry no object IDs until G4). |
| Consent and data use | No consent, DUA or permitted-use record in the schema or semantic catalog. | Missing. |
| Erasure | No erasure path; history is append-only by design. | Needs O19 (GoliathApp W14 `ShredSubject` destroys keys only). |
| Remote access to workers | RunPod pods keep `sshd` and Jupyter running (`deploy/runpod/keepalive.sh:5`). | No recorded, approved remote-admin sessions. |
| CI security scanning | `.github/workflows/pr.yml` has no CodeQL, dependency audit, secret scanning or SBOM. | O3 (reuse the GoliathApp W1 format). |
| Intent in docs | PHI stays inside the host institution firewall; year-one work uses de-identified or public data (`docs/research/florida-community-access-partnership-brief.md:294`, `docs/research/GoliathOmics_Education_Addendum.md:128`). | Not enforced by code. |

### 1.3 External storage inventory

| Store | What lands there today | How workers reach it | TLS | Access logging used | Integrity | BAA (checked 2026-12-07) |
|-------|-----------------------|----------------------|-----|---------------------|-----------|--------------------------|
| Backblaze B2 (new-data bucket) | FASTQ, QC JSON, H5 and the archive manifest when it is the sample destination (`workers/methyl_worker/sample_archive.py:100-180,296-378`) | Long-lived bucket keys injected into every RunPod pod from RunPod secrets (`deploy/runpod/upsert_worker_template.py:63-64`), kept in a node-local `secrets.env` (`deploy/runpod/README.md:42`) | HTTPS configured; `http://` endpoints also accepted (`packages/methyldomain/methyl_domain/platform_storage.py:24-30`) | None | MD5 in object metadata; SHA-256 compared only when the provider returns one (`workers/methyl_worker/cloud_transfer.py:222-255`, `sample_archive.py:162`) | Offered to covered entities; availability to a business associate unverified |
| RunPod global volume `/work` | FASTQs until archived, trimmed FASTQs, QC JSON, H5, action logs, manifests, references, release trees (`workflow_engine/contract/SamplePrepFlow.md:176-178`, `deploy/runpod/README.md:9-23`) | Mounted read-write by every pod; files world-readable because the volume ignores permission bits (`deploy/runpod/README.md:9`) | Provider-internal | None documented or used | None beyond the archive MD5 | Only at a spend of at least USD 3,000 per month |
| RunPod container-local disk | Staged FASTQs, BAMs, tool temp files (see 1.4) | Local to one pod | n/a | None | None | As RunPod |
| myQNAPcloud (long-term, hot and cold) | Archived sample objects when it is the destination | Long-lived keys from RunPod secrets (`upsert_worker_template.py:65-66`) | HTTPS configured | None | As B2 | Unverified |
| Customer S3 / Azure Blob FASTQ sources | Raw FASTQs (read only) | Credentials in the task's typed source; non-vault auth modes carry concrete keys (`workers/methyl_worker/fastq_source.py:222-270`, `packages/methyldomain/methyl_domain/storage_secrets.py:223-249`) | HTTPS for Azure (`cloud_transfer.py:156-159`); S3 as configured | Customer-side, if enabled | Size and mtime | Customer-owned; not checked by the audit |
| Neon PostgreSQL | All clinical tables, Meta objects and histories, workflow runs | Gateway and portal only | `require` (see 1.2) | Provider-side only | Ledger hash chains | Scale plan only |
| Vultr (gateway host) | Task payloads, gateway logs | Workers over HTTPS through nginx (`docs/deploy-targets.md:122`) | TLS at nginx | Server logs | n/a | Offered |
| Cloudflare | Not referenced by any deploy script or profile in this repository | — | — | — | — | Enterprise plan only |

### 1.4 BAM locality: confirmed control, with gaps

**Control (confirmed).** BAMs are temporary and never leave the align worker's local disk. The BAM
directory is always under the worker-local scratch root (`packages/methylutils/methyl_utils/local_align.py:26-46`);
worker start refuses a scratch root on the shared `/work` mount (`scripts/check_local_scratch.sh:53-57`);
the BAM chain is hard-pinned to the align worker and ends with `sample.delete_bam`
(`workflow_engine/contract/SamplePrepFlow.md:5,35-50`), which removes the directory
(`local_align.py:66-73`); neither `sample_archive.py` nor `h5_upload.py` uploads BAMs. The only persisted
raw artifact is the FASTQ; the persisted derived artifacts are QC JSON, H5 and manifests.

**Gaps:**

- The `/work` guard runs only in the start script. The Python resolver accepts any `METHYL_LOCAL_TMP` or
  `TMPDIR` (`local_align.py:26-34`), so a worker started another way could put BAMs on shared storage.
- A pod that dies mid-sample leaves the BAM until the boot sweep (72 hours by default, and `0` disables
  it; `check_local_scratch.sh:16-20`) or until the container is replaced.
- BAMs and staged FASTQs are plaintext on the scratch disk, and the directory name contains the sample ID
  slug (`local_align.py:37-41`). Deletion is `rmtree`, not a secure erase.
- On RunPod the scratch disk is provider hardware, so RunPod transiently holds every BAM: they fall under
  the same tier rules as the FASTQ they came from.

Work item O6 closes these.

### 1.5 Corrections to the input audit

The input audit (read-only, 2026-12-07, GoliathOmics `33cf162`) was checked claim by claim. Most claims
hold. These did not, or needed narrowing or widening:

| Audit claim | What the code shows |
|-------------|---------------------|
| `Patients` holds `Name` … in plaintext (read as patient names) | Corrected by the owner: `Name` holds the **institution-assigned patient code**, never a person's name. The real gaps are that the field is labelled `name` in Meta and the semantic catalog, and that no validation rejects a value that looks like a name, MRN, SSN, phone number or date (section 1.2). Whether the code is de-identified under 164.514(c) depends on how the institution assigns it, which is why O23 requires an attestation. |
| Failure path `runner.py:262-270` submits `str(exc)` | Three paths, `runner.py:241-272`: operator stop sends `fail_task` with the exception text appended; schema validation sends `fail_task` with `str(exc)` (Pydantic messages can echo input values); any other exception is submitted as a **result** with output `{"error": str(exc)}`, a raw dictionary that bypasses the `extra="forbid"` output models. |
| `record_history` full before/after copies at `:35-47` | Columns at `:33-34`; whole-row copies in the trigger at `:76-79` and as a baseline of every existing row at `:157-159`, for the tables at `:119-122`. |
| (Not in the audit) | The Meta dual-write flags and the one-time backfill copy clinical rows, including patients, into `"Meta"."ObjValues"` and so into its append-only history (`10_omics_meta_clinical_classes.sql:9-24`, `12_omics_meta_backfill_api.sql:1`). |
| Only Neon `sslmode=require` | Also the deploy driver defaults to `require` and passes it to the gateway (`scripts/deploy_target.sh:417,919`); three scripts default or fall back to `prefer` (see 1.2). GoliathApp's Python clients refuse anything below `verify-ca` (`goliath_worker/pg_tls.py`) and, from `322e95d`, the platform host refuses anything below `verify-full`; whether the deployed gateway accepts `require` depends on the pinned wheel, so O0 moves every target to `verify-full`. |
| Uploads go to "Backblaze B2 / RunPod `/work` and myQNAPcloud" | `archive_sample` uploads from `/work` to one typed destination (`file`, `s3` or `azure_blob`; `packages/methyldomain/methyl_domain/sample_storage.py:41-59`); `/work` is the shared working volume, not an archive target. Not in the audit: **every pod holds long-lived B2 and long-term storage keys** (`deploy/runpod/upsert_worker_template.py:63-66`), `/work` is read-write and world-readable for every pod (`deploy/runpod/README.md:9`), and `http://` storage endpoints are accepted (`platform_storage.py:24-30`). |
| Worker client optional pinned CA `client.py:104-120` | Pinning is `materialize_gateway_ca_file` and `gateway_ssl_context` at `workers/methyl_worker/client.py:78-130`. The Omics worker's own default gateway URL is `http://localhost:8080/v1` (`workers/methyl_worker/platform_env.py:60`). |
| BAMs stay on worker-local scratch | Confirmed, with the gaps in 1.4. FASTQs and action logs sit on shared `/work` until archive and clean-up (`SamplePrepFlow.md:178`, `action_run_log.py:74-76`). |
| No CI security scanning in Omics | Confirmed. CI does already verify PostgreSQL TLS (`pr.yml:250-251`). |

### 1.6 What breaks when the GoliathApp pin moves

GoliathOmics CI and releases build everything from the pinned GoliathApp commit (`.github/workflows/pr.yml`
reads `.goliath/goliathapp_portal_baseline.ref` for the SQL, the domain compiler and the gateway). Moving
the pin from `cf754c5` to `b76ee22` changes these behaviours. O0 handles every row.

| Change in GoliathApp | Where it bites in GoliathOmics |
|---|---|
| `goliath-export-action-schemas --check` now runs the W17 output policy (`goliath_app/actions/schema_export.py`, `23c13e0`) with GoliathApp's own exemption file | The CI step at `.github/workflows/pr.yml:315` fails: the committed `schemas/actions/catalog.json` has 73 action output schemas with about 91 top-level string fields lacking `enum`, `pattern`, `maxLength` or `format` (mostly `schema_version`, also `sampleId`, `qcPath`, `outputDir`, `remotePrefix`, `reason`, `detail`). Omics cannot add exemptions to GoliathApp's file, so the fields need bounds in the Omics task models |
| `wf.sp_worker_fail_task` rejects error codes not in `wf.error_code_catalog`; detail text is limited to 160 characters from `^[A-Za-z0-9 _.:/=\-,()#]+$` | `workers/methyl_worker/runner.py:241-262` sends `WORKER_STOPPED_ERROR_CODE` (4099, `execution_handle.py:16`) and `TASK_VALIDATION_ERROR_CODE` (4001, `task_validation.py:12`) with `str(exc)` appended. Both codes are unregistered, and exception text usually fails the character check, so the fail call is refused and the task hangs until its lease expires |
| `wf.sp_worker_submit_result` validates outputs against the action's closed schema | The catch-all path (`runner.py:264-270`) submits `{"error": str(exc), "capability": ...}`, which is refused by any closed schema, and leaks exception text where a schema is open |
| Worker IP bind on by default; fails closed without `allowed_source_cidrs` (`workflow_engine/rest/auth.py:198-212`) | RunPod pods have no stable egress IP; partner-site workers need their egress CIDRs registered per cluster |
| `cfg.storage_expand` emits `credential_ref` with no keys | `workflow_engine/ops/storage_profile.py` uses it; `packages/methyldomain/methyl_domain/storage_secrets.py:resolve_secret_payload` (`:223-249`) passes unknown auth modes through unchanged, so a cfg-expanded S3 or Azure location has no usable credentials. Whether production workers depend on this is verify-first step V1 |
| Enrollments single-use and expiring after 24 hours (`wf.sp_worker_enroll`) | Whether RunPod restarts re-use an enrollment token is verify-first step V2 (`scripts/provision_worker_node.sh` `do_enroll`, `deploy/runpod/goliath-worker-start.sh`, `workers/methyl_worker/__main__.py` `enroll`) |
| Platform host refuses `sslmode` below `verify-full` (W3) | `deploy/targets/goliath-test.json:57` uses `require`; `scripts/deploy_target.sh:417,919` defaults to `require` |
| `GATEWAY_REQUIRE_ENTRA` truthy stops the gateway | `deploy/env/gateway.env.example:20` has a commented `GATEWAY_REQUIRE_ENTRA=1` |
| `apply_schema.sh` now applies ten more `platform_*.sql` files; re-apply is safe since `c43448d` | `docs/architecture/database-population.md` and the release re-apply path must list and test them |

## 2. Deployment options

Cost is a key constraint: BAA-covered tiers of storage, database and compute are much more expensive
than the tiers in use today. The options are listed from preferred and cheapest to most expensive.

!!! warning "Three statements that hold for every option"
    1. **Encryption alone does not remove the BAA requirement.** HHS guidance says a cloud service
       provider that creates, receives, maintains or transmits electronic PHI is a business associate
       even if the data is encrypted and the provider holds no key
       ([HHS: Guidance on HIPAA and cloud computing](https://www.hhs.gov/hipaa/for-professionals/special-topics/health-information-technology/cloud-computing/index.html)).
       Encryption, hashing and logging are added on top of de-identification, never instead of it.
    2. **Expert Determination (45 CFR 164.514(b)(1)) is the evidence that genomic data outside the
       partner is not PHI.** Raw reads can identify a person even after bisulfite conversion, and Safe
       Harbor's identifier list does not address that. Clinical fields in the results tier use Safe Harbor
       (164.514(b)(2)) plus coded IDs (164.514(c)); the results tables are also reviewed in the
       determination ([section 3.4](#34-results-tier)).
    3. **If any file or row held by a provider is PHI, that provider is a business associate and requires
       a BAA.** The controls below are designed to prevent and detect that; a healthcare privacy attorney
       should confirm the chosen model before real patient data flows (OD2).

### Option 1 — on-premises workers (preferred, cheapest)

GoliathOmics workers run on the partner institution's servers and read samples from the partner's own
storage. PHI and raw FASTQs never leave the covered entity. Goliath's external storage vendors never hold
PHI. The Goliath-hosted platform (gateway, results database, portal) coordinates the work and keeps only
coded results.

Conditions:

- **(a) Only coded data flows back.** Everything that leaves the partner for the Goliath-hosted platform
  — task claims and results, heartbeats, worker enrollment, deploy and Rollouts reports, log lines, file
  paths, error strings, QC values and any derived file — carries only partner-assigned random codes and
  no identifiers. Enforced by the output allow-list and sanitized errors (O4), coded-ID validation (O5)
  and an egress check on the worker and the gateway (O9). Partner firewall rules allow the workers to
  reach only the gateway and the release download host.
- **(b) Remote administration.** If Goliath staff administer those workers remotely and could reach PHI,
  the partner will likely require Goliath to sign **the partner's BAA**: one agreement with the
  institution, not BAAs with storage vendors. Remote administration is least privilege and logged
  (O17): partner-approved, time-boxed sessions through the partner's own access path, named accounts with
  MFA, an admin role that manages the worker service but cannot read partner storage, sessions recorded
  by the partner, file transfer off-site disabled, and no PHI copied to any Goliath system.
- Raw FASTQs, BAMs and per-CpG H5 matrices stay on partner storage. If a study needs per-CpG matrices
  centrally, they leave only under the results-tier rules and an Expert Determination that covers them.
- If the partner instead sends FASTQs to Goliath, that is Option 2.

### Option 2 — honest broker sends coded, de-identified FASTQs

The partner (covered entity) keeps identities and the code map and sends only coded, de-identified FASTQs
plus minimum-necessary clinical fields. GoliathOmics never receives PHI, so no BAAs with storage or
database vendors. This relies on an Expert Determination that the FASTQs and derived files, as prepared
and under the stated conditions, carry a very small re-identification risk. GoliathOmics enforces it
technically: the partner-run export tool and the Goliath intake gate (O8) apply random UUID file names,
read-header rewrite, client-side encryption and hashing, and reject anything with identifiers;
platform-brokered access and provider access logs monitor every read and write (workstream S); DUAs are
tracked per study (O12).

### Option 3 — Goliath-held identity vault, de-identified external storage

GoliathOmics holds identities in a small identity vault on BAA-covered infrastructure (Neon Scale plan,
or PostgreSQL on Vultr with a BAA; OD4) as a business associate of the partner. External storage gets
only de-identified, encrypted data backed by an Expert Determination, so storage needs no BAA. Needs the
customer BAA and the vault-host BAA.

### Option 4 — full PHI with BAAs everywhere (most expensive)

Every vendor that holds or processes the data signs a BAA: database (Neon Scale), compute (RunPod at a
spend of at least USD 3,000 per month), object storage (B2 availability to a business associate
unverified), long-term archive (QNAP unverified, likely replaced), gateway host (Vultr) and Cloudflare
(Enterprise) if it is ever put in front of the portal.

### Comparison

| | Option 1 on-prem workers | Option 2 honest broker | Option 3 Goliath vault | Option 4 full PHI |
|---|---|---|---|---|
| Where PHI lives | Partner only | Partner only | Partner and the Goliath vault | Everywhere |
| Goliath's HIPAA role | Likely business associate of the partner if remote admin can reach PHI; otherwise attorney to confirm | Not a business associate if it never receives PHI; attorney to confirm | Business associate | Business associate |
| BAAs needed | At most one: the partner's BAA | None with vendors; DUA with the partner | Customer BAA plus vault-host BAA | Customer BAA plus every vendor |
| Evidence that Goliath-held data is not PHI | Coded IDs and Safe Harbor fields; Expert Determination only for genomic matrices that leave the site | Expert Determination for FASTQ and derived files; Safe Harbor for clinical fields | As Option 2 for tier 2 | n/a |
| Cost implications (owner to price) | Partner-site servers with GPUs, supplied by the partner or by Goliath; Goliath HIPAA program if a BAA is signed; current storage tiers | Expert Determination engagement; DUA legal work; current storage tiers | Option 2 costs plus one BAA-covered database tier and the HIPAA program | BAA tiers for every vendor; highest |

### Work items per option

| Item (section 7) | Opt 1 | Opt 2 | Opt 3 | Opt 4 |
|---|---|---|---|---|
| V1, V2 verify first; O0 pin bump | Yes | Yes | Yes | Yes |
| O1–O6, S2 hygiene | Yes | Yes | Yes | Yes |
| O5, O12, O13, O21–O24 codes, classification, read audit, consent and attestation | Yes | Yes | Yes | Yes |
| O7, O9–O11, O14, O15 results tier and egress | Yes | Yes | Yes | Yes |
| O8 FASTQ and derived-file preparation | For anything that leaves the site | Yes | Yes | Recommended |
| O16, O17 on-prem workers and remote admin | Yes | — | — | — |
| S1–S10 external storage | For Goliath-hosted stores that receive coded results | Yes | Yes | Yes (still required for audit) |
| O19 erasure, O20 restore drill | Yes | Yes | Yes | Yes |
| O18 identity vault | — (partner holds the map) | — (partner holds the map) | Yes | Yes |
| GoliathApp G1–G8 | G2, G4–G7 (G3, G8 if S4 is used) | G2–G7 (G8 if S4 is used) | All | All |

## 3. Data rules

Below, **tier 1** is wherever PHI may be (the partner in Options 1–2; also the Goliath vault in Option 3;
everything in Option 4). **Tier 2** is everything else: the Goliath-hosted platform, the results tier and
external storage. Tier 2 holds only coded, de-identified data.

### 3.1 Coded IDs

- Study subject and sample codes are random (cryptographically secure generator), never derived from PHI
  (no hash or transformation of a name, record number, `ExternalID`, `SampleName` or date), and not
  otherwise translatable to the individual (164.514(c)). In Options 1–2 the partner assigns them and
  keeps the map; Goliath never receives the map or the mechanism. In Option 3 the vault assigns them.
- The institution-assigned patient code held today in `Patients.Name` is such a code. It is relabelled
  "Patient Code" (O21), validated so that names, MRNs, SSNs, phone numbers and dates are rejected (O22),
  and accepted only from institutions that attest their codes are random and not derived from
  identifiers (O23).
- These codes are the only identifiers in paths, object keys, BAM headers, manifests, log lines, task
  payloads, results and errors (O5).

### 3.2 FASTQ and derived outputs (QC JSON, H5, manifests)

The FASTQ is the only persisted raw artifact; QC JSON, H5 and manifests are the persisted derived ones.
The same rules apply to all of them whenever they are stored outside the partner:

- **Random UUID names.** Each file is renamed to a randomly generated UUID (version 4), not derived from
  the sample, the patient or the original file name. The map from original name to UUID stays in tier 1
  only (the partner in Options 1–2, the vault in Option 3).
- **No identifiers or dates in storage paths, prefixes or object metadata.** Keys look like
  `<study code>/<UUID>.<kind>`; provider metadata holds only the content hash and format version. Dates
  needed for operations live in the platform's own ledgers, not in keys or metadata.
- **Only conforming keys are uploaded or reported.** GoliathApp's `portal.storage_access_audit` stores
  `object_key` verbatim in an append-only ledger. The worker refuses to upload, or to report to
  `POST /v1/workers/storage/audit`, any key that does not match `<study code>/<UUID>.<kind>`, so an
  identifier can never become permanent in the audit ledger (guardrail 9, O5, O8).
- **Read-header rewrite.** Before upload the worker or export tool rewrites every FASTQ read header to a
  neutral counter (mates keep the same counter), removing instrument, run number, flow cell, lane, tile
  and x/y coordinates, index sequences and any comment, all of which could link to a sequencing run sheet.
  Quality lines' optional repeated header is emptied.
- **Allow-listed content in derived files.** QC JSON fields and H5 attributes follow a closed allow-list:
  no free text, no source paths, no read names, no original file names, no dates other than the
  platform's own processing time where required.
- **Client-side encryption before upload** with a data key from the platform key provider (S4), and
  **SHA-256 recorded at upload** of both plaintext and ciphertext (S5).
- **Potentially identifying.** Reads may identify a person even after bisulfite conversion, and per-CpG
  matrices can carry some genotype information. FASTQs, BAMs and H5 matrices are treated as potentially
  identifying unless an Expert Determination concludes otherwise for that file kind and its conditions.
  Until then they stay in tier 1.

### 3.3 BAM control

BAMs are temporary, are created only on the align worker's local disk, are never uploaded and are deleted
at the end of the sample (section 1.4). This becomes a stated, tested control in O6. In Option 1 that
disk is the partner's server; in Options 2–3 it is the compute provider's, so BAMs inherit the tier of the
FASTQ they came from.

### 3.4 Results tier

What Goliath persists — per-sample results (QC metrics, cell-type proportions, summary and classifier
scores, and per-CpG matrices where a study needs them) and minimum-necessary clinical fields — goes to a
cloud store: Neon or a similar managed PostgreSQL for rows, an object store for matrices. **That store
needs no BAA only if everything in it is de-identified:**

- **Keyed by partner-assigned random codes** (164.514(c)), with the map kept by the partner (section 3.1).
- **Clinical fields meet Safe Harbor:** dates are year only (no birth, collection or diagnosis dates);
  ages over 89 are aggregated as "90 or older"; no geography below state; no names, record numbers,
  account numbers, contacts, device or other identifiers. `Height` and `Weight` are kept only if a study
  needs them (otherwise BMI); `Stage` and receptor status are covariates.
- **Enforced by schema constraints and an intake validator** (O7): typed columns with enums and ranges
  (age 0–90 where 90 means 90 or older, year columns only, no free-text clinical columns), and
  `omics/ResultsIntake.Validate`, which checks every incoming row against the per-disease field contract
  (extending `portal."DiseaseFieldContract"`) and refuses the whole batch on any failure.
- **Reviewed in the Expert Determination.** Safe Harbor also requires no actual knowledge that the
  remaining data could identify a person, and genomic results change that picture, so the expert reviews
  the result tables too. Genome-wide per-CpG values can carry limited genotype information at CpGs that
  overlap common SNPs; cell-type proportions and summary scores are low risk. O15 masks or flags
  SNP-overlapping CpGs (against a common-variant reference list) before matrices enter the results tier,
  and stores per-CpG matrices only for studies that need them.
- **Any row that fails these rules makes the holding provider a business associate requiring a BAA.**
  The validator refuses such rows at write time, a scheduled scan (S9) re-checks stored data, and a hit
  opens a `platform/SecurityIncident` (W10) to remove the data and assess it as a possible breach.

## 4. Data flow

Monitoring points: **M1** read-access ledger (`portal.access_audit`, W8, O13); **M2a** worker and portal
storage access reports (`portal.storage_access_audit`, self-reported, from O5/O8 on); **M2b** storage grant
ledger (S3, after G2); **M3** provider or partner storage access logs (S6, the only evidence independent of
the worker); **M4** key-release ledger (S4, after G3); **M5** reconciliation (S7); **M6** export and intake
gate records (O8); **M7** egress ledger (O9); **M8** remote-admin session records (O17).

```mermaid
flowchart LR
  subgraph P["Partner institution - covered entity - holds all PHI"]
    PID["Identities and code map - never leave"]
    PST["Partner storage - raw FASTQ"]
    PW["Option 1 on-prem worker - BAM on local disk only"]
    PEG["Egress check - M7"]
    PHB["Option 2 export tool - UUID names, header rewrite, encrypt, hash - M6"]
  end
  subgraph V["Option 3 only - BAA-covered Goliath vault"]
    VAULT["Identity vault - identifiers, code map, consent"]
  end
  subgraph G["Goliath-hosted platform - coded IDs only"]
    HOST["Platform host and portal - M1"]
    RES["Results tier - Neon or similar - Safe Harbor fields, partner codes"]
    GW["Gateway - task payloads, results, error codes"]
    BRK["StorageGrant broker - M2b, after G2"]
    KP["KeyProvider - key releases M4"]
    LED["Append-only ledgers"]
    REC["Reconciliation - M5 - opens SecurityIncident"]
  end
  subgraph X["External storage and compute - no BAA - coded, de-identified, encrypted only"]
    RW["RunPod workers - BAM on container disk only"]
    B2["Backblaze B2"]
    WORK["RunPod volume work"]
    QN["myQNAPcloud archive"]
  end
  USER["Authorized user"] -->|"MFA and step-up"| HOST
  ADM["Goliath administrator"] -->|"Option 1 partner-approved recorded session - M8"| PW
  HOST --> RES
  HOST -.->|"Option 3 step-up re-identification"| VAULT
  PST -->|"partner-local read - partner logs M3"| PW
  PW --> PEG
  PEG -->|"pull tasks, return coded results and error codes"| GW
  PST --> PHB
  PHB -->|"presigned PUT - M2a, M2b and M3"| B2
  GW -->|"validated results"| RES
  BRK -->|"grant per task"| GW
  RW -->|"pull tasks over HTTPS"| GW
  RW -->|"presigned GET or PUT - M2a, M2b and M3"| B2
  RW -->|"mounted - M4 only"| WORK
  RW -->|"presigned PUT - M2a and M2b"| QN
  RW -->|"data key per task - M4"| KP
  B2 -.->|"server access logs - M3"| LED
  BRK --> LED
  KP --> LED
  HOST --> LED
  PEG -.->|"egress records - M7"| LED
  LED --> REC
```

Where a store has no provider log (RunPod volumes today, myQNAPcloud until verified), the only monitoring
point is M4: objects there are ciphertext, and every decryption needs a data key released by the
platform and recorded. That records every *usable* read, not every byte read (S8).

## 5. Before real patient data flows

| Condition | Opt 1 | Opt 2 | Opt 3 | Opt 4 |
|-----------|-------|-------|-------|-------|
| Healthcare privacy attorney has confirmed the model (OD2) | Yes | Yes | Yes | Yes |
| V1, V2 answered; O0 done (GoliathApp `b76ee22` or later pinned, CI green) | Yes | Yes | Yes | Yes |
| Phases A and B done; every institution has an active code attestation (O23) | Yes | Yes | Yes | Yes |
| Phase C done (O7, O9–O11, O14, O15; O8 where data leaves the site) | Yes | Yes | Yes | Yes |
| O16, O17 done; partner BAA signed if remote admin can reach PHI | Yes | — | — | — |
| Phase E (S1–S10) done for every store that receives data, including G2 | Results stores only | Yes | Yes | Yes |
| G4 (object IDs in semantic read audit) and G6 (bounded storage audit input) merged in GoliathApp and pinned | Yes | Yes | Yes | Yes |
| G1, G3, G8 merged and pinned (encryption on write paths, storage-object keys, production key provider) | If S4 is used | If S4 is used | Yes | Yes |
| Expert Determination covers every file kind stored outside the partner (OD3) | Only if matrices leave | Yes | Yes | — |
| DUA per study signed | Yes | Yes | Yes | Yes |
| Customer BAA; vault-host BAA | — | — | Yes | Yes, plus every vendor |
| Non-code items in section 8 | Yes | Yes | Yes | Yes |

## 6. Risks ranked

Ranked by likelihood × impact, and by how hard the gap is to fix once real data exists. Anything that
writes into an append-only history or ledger (R1, R5, R18) must be fixed before data, not after.

| # | Risk | Rank | Why | Fixed by |
|---|------|------|-----|----------|
| R1 | Patient code field labelled `name` and `ExternalID` undocumented, with no validation, copied into two append-only histories and into `Label` | Critical | One real name, MRN or date typed into either field is permanent without purging history, and makes the results store hold PHI | O21, O22, O23, O24, O11 |
| R2 | Identifiers in file names, paths, BAM headers, FASTQ read headers, manifests and logs | Critical | Makes the receiving provider a business associate without a BAA | O5, O8, S9 |
| R3 | Genomic data is identifying; no determination | Critical | Tier 2 would hold PHI | OD3, O8, O14, O15 |
| R18 | Identifiers in object keys reach `portal.storage_access_audit`, an append-only ledger that stores `object_key` verbatim and accepts rows from any portal session | Critical once storage is reported | Permanent PHI in a GoliathApp ledger | O5, O8 (UUID-only keys enforced before any report), G6 |
| R4 | Free-text errors, `stdout_tail` and `domainSample: Any` leave the worker; W16 and W17 checks are shallow | High | Leaks identifiers from partner sites into append-only history | O0, O4, O9 |
| R5 | Clinical fields not constrained to Safe Harbor | High | One non-compliant row makes the results store a business associate | O7, O10 |
| R6 | Long-lived storage keys on every pod (plus `GH_TOKEN` and `CURSOR_API_KEY`, `deploy/runpod/upsert_worker_template.py:61-67`); shared `/work` world-readable by all pods | High | One compromised pod reads or deletes everything | S3 (needs G2), S8, O16 |
| R7 | No provider access logging or reconciliation on any store; the inherited storage ledger is self-reported | High | "Every read and write monitored" unmet; breach scoping impossible | S6, S7 |
| R8 | Gateway logs in as the database owner | High | Owner can disable ledger triggers; anchors are in the same database (G7) | O1, G7 |
| R9 | Unverified database TLS; `http://` storage endpoints and Omics worker gateway URL accepted | High | Silent interception | O0, O2, S2 |
| R10 | Uncontrolled remote access to workers (`sshd`, Jupyter) | High in Option 1 | Staff access to partner PHI without approval or record | O16, O17 |
| R19 | Breaking GoliathApp defaults (IP bind, error catalog, `credential_ref`, single-use enrollment) push operators toward opt-outs or long-lived keys | High during O0 | Silent weakening of controls | O0, V1, V2, OD16 |
| R11 | Semantic read audit records no object IDs | Medium | 164.312(b); breach scoping by subject impossible | O13, O24, G4 |
| R12 | BAM locality enforced only at start-up; leftovers after crashes | Medium | BAMs on shared or long-lived storage | O6 |
| R13 | No consent or DUA tracking | Medium | Processing outside the permitted purpose | O12 |
| R14 | No erasure path compatible with append-only history | Medium | Cannot honour deletion or withdrawal | O19 |
| R15 | MD5-only integrity; no immutability | Medium | Tampering undetectable | S5 |
| R16 | No CI security scanning in Omics | Medium | Vulnerable dependencies and committed secrets | O3 |
| R17 | No risk analysis, policies, officers, training or breach procedure | Medium | Compliance cannot be shown | Section 8 |

## 7. Implementation plan

This section is the implementation brief. It is written for a coding agent working in this repository
without other context. Work **one item per pull request**, in the order of section 7.2, unless an item says
it can run in parallel. Each item lists its goal, the files to touch, what to do, exact acceptance
criteria, the tests to add or run, and what is out of scope. Item numbers (O, S, V, G) are stable: earlier
discussions and the risk table use them.

Sizes: **S** = one SQL file or one module plus tests; **M** = SQL plus worker or deploy changes and
end-to-end tests; **L** = cross-cutting, with a migration and verification functions.

### 7.1 Guardrails (apply to every item)

1. **GoliathApp knows nothing about child apps.** GoliathOmics extends GoliathApp only through Meta
   (`omics/*` classes that subclass or reference `platform/*` classes), its own schema files, semantic
   catalog entries, adapters in this repository and the documented extension points (gateway routes,
   `wf.*` worker APIs, `portal.sp_session_*` functions, `goliath-export-action-schemas`). Never patch
   GoliathApp code from this repository and never add Omics names to GoliathApp.
2. **Only David changes `platform/*` classes** and anything else in GoliathApp. When an item needs a
   GoliathApp change, stop and record it as a G item (section 7.3); do not work around it in Omics.
3. **No typed JSON in the UX.** Every value a person enters is a typed form field (enum, number, date in
   UTC, reference picker or bounded text). Never ask a user to type or paste JSON.
4. **Database changes only through the official scripts.** Omics DDL goes in a new idempotent
   `database/schema/NN_*.sql` file, listed in `scripts/domain_schema_order.sh` and applied by
   `scripts/apply_domain_schema.sh`; seeds go through the existing seed modules (for example
   `python -m goliath_omics.seed.meta_classes`). GoliathApp's schema is applied only with its
   `workflow_engine/sql_pg/apply_schema.sh` and seed scripts. **Never run
   `scripts/ci/platform_host_e2e_pg_seed.py` (GoliathApp) against production.** No hand-written SQL against
   any shared database.
5. **Take a Neon backup branch before any change to a real database.** The old Neon GoliathOmics database
   is **read-only**: never write to it. Deleting data needs David's explicit approval.
6. **UTC everywhere:** `timestamptz` columns named `*_at_utc` (SQL) or `*AtUtc` (Meta), `datetime.now(timezone.utc)`
   in Python, ISO 8601 with `Z` in payloads.
7. **No secrets and no patient data, real or made up,** in code, tests, fixtures, docs or commit messages.
   Tests use obviously synthetic codes (for example `TST-0000-0001`) and planted test strings that are
   labelled as such; never realistic names, MRNs, SSNs or dates of birth.
8. **No Azure resources** are created by this work, and no paid tier is enabled without David's approval.
9. **Only UUID object keys reach storage or ledgers.** Object keys have the form
   `<study code>/<UUID v4>.<kind>`. A worker refuses to upload, and refuses to report to
   `POST /v1/workers/storage/audit`, any key that does not match.
10. **Mark the Patient code `sensitive`, not `restricted`,** until GoliathApp encrypts on its write paths
    (G1). The same applies to every Omics clinical field.
11. **Docs explain PostgreSQL population.** Any item that adds or changes a schema file, seed or apply step
    updates `docs/architecture/database-population.md` (what is applied, in which order, by which script,
    as which role) and `database/schema/README.md`.
12. Keep CI green: `.github/workflows/pr.yml` (Pyrefly, `workers/tests`, the schema and Meta tests, the
    action-schema check, deploy-script tests, docs build). Update `pyrefly-baseline.json` only to remove
    entries, never to hide new errors.

### 7.2 Order at a glance

| Step | Item | Size | Depends on | Blocked by GoliathApp |
|---|---|---|---|---|
| 0.1 | V1 Verify production worker credential source | S | — | — |
| 0.2 | V2 Verify RunPod enrollment on restart | S | — | — |
| 0.3 | **O0 Pin GoliathApp `b76ee22`+ and fix compatibility** | M | V1, V2 | — |
| A.1 | O2 Verified database TLS everywhere | S | O0 | — |
| A.2 | O4 Worker output allow-list and code-only errors | M | O0 | — |
| A.3 | S2 TLS-only storage and gateway endpoints in the Omics worker | S | O0 | — |
| A.4 | O1 Gateway runs as `goliath_gateway` | M | O0 | — |
| A.5 | O3 CI security scanning | S | O0 | — |
| A.6 | O6 BAM locality as a tested control | S | — | — |
| B.1 | O21 Relabel `Patients.Name` as "Patient Code" | S | — | — |
| B.2 | O22 Validation of the patient code and `ExternalID` | M | O21 | — |
| B.3 | O5 Coded IDs only | M | O22 | — |
| B.4 | O24 Classify Omics fields and enable read audit | S | O0, O21 | — |
| B.5 | O13 Read audit with object IDs | S | O24 | G4 (or Omics fallback) |
| B.6 | O12 Consent and DUA tracking | M | — | — |
| B.7 | O23 Institution code attestation | S | O12 | — |
| C.1 | O10 Minimum-necessary review | S | OD3 | — |
| C.2 | O7 Results-tier constraints and intake validator | M | O10, O22 | — |
| C.3 | O14 File kinds and determination record | S | OD3 | — |
| C.4 | O8 FASTQ and derived-file preparation | L | O5, O14 | — |
| C.5 | O9 Egress check | M | O4, O5 | — |
| C.6 | O15 SNP-overlapping CpGs | M | O14 | — |
| C.7 | O11 History clean-up (and field encryption later) | L | O10, O24 | G1 for the encryption part |
| D.1 | O16 On-prem worker profile | M | O9, S2 | — |
| D.2 | O17 Remote-admin sessions | M | O16 | — |
| E.1 | S1 Storage inventory as Meta | S | O0 | — |
| E.2 | S5 Integrity and immutability | M | S1 | — (S4 part needs G3) |
| E.3 | S3 Brokered short-lived access | L | S1 | **G2** |
| E.4 | S4 Client-side encryption | L | S3 | **G3, G8** |
| E.5 | S6 Provider access logging | M | S1 | — |
| E.6 | S7 Reconciliation | M | S6 (S3 when available) | — |
| E.7 | S8 Stores that cannot log every access | M | S1; OD7, OD8 | S4 path needs G3 |
| E.8 | S9 Tier-2 content scan | S | O5, O7, S5 | — |
| E.9 | S10 Retention and deletion | M | S5 | S4 path needs G3 |
| F.1 | O19 Erasure | M | O11, S10 | — |
| F.2 | O20 Restore drill | S | O19 | — |
| G.1 | O18 Identity vault (Option 3 only) | L | O12, O24 | **G1, G8** |

```mermaid
flowchart LR
  subgraph P0["Phase 0 - verify and pin"]
    V1["V1 Credential source"] --> O0["O0 Pin bump"]
    V2["V2 Enrollment reuse"] --> O0
  end
  subgraph PA["Phase A - hygiene"]
    O2["O2 DB TLS"]
    O4["O4 Outputs and errors"]
    S2["S2 TLS-only endpoints"]
    O1["O1 Gateway role"]
    O3["O3 CI scanning"]
    O6["O6 BAM locality"]
  end
  subgraph PB["Phase B - codes, classification, audit, consent"]
    O21["O21 Patient Code label"] --> O22["O22 Code validation"] --> O5["O5 Coded IDs"]
    O24["O24 Sensitivity and AuditReads"] --> O13["O13 Read audit"]
    O12["O12 Consent and DUA"] --> O23["O23 Code attestation"]
  end
  subgraph PC["Phase C - de-identification and results tier"]
    O10["O10 Minimum necessary"] --> O7["O7 Intake validator"]
    O14["O14 Determination"] --> O8["O8 FASTQ preparation"]
    O9["O9 Egress check"]
    O14 --> O15["O15 SNP CpGs"]
    O11["O11 History clean-up"]
  end
  subgraph PD["Phase D - on-prem workers"]
    O16["O16 Worker profile"] --> O17["O17 Remote admin"]
  end
  subgraph PE["Phase E - external storage"]
    S1["S1 Inventory"] --> S5["S5 Integrity"]
    S1 --> S3["S3 Brokered access - G2"] --> S4["S4 Encryption - G3, G8"]
    S1 --> S6["S6 Provider logs"] --> S7["S7 Reconciliation"]
    S8["S8 Unlogged stores"]
    S9["S9 Content scan"]
    S10["S10 Retention"]
  end
  subgraph PF["Phase F - erasure and operations"]
    O19["O19 Erasure"] --> O20["O20 Restore drill"]
  end
  O0 --> O2
  O0 --> O4
  O0 --> O24
  O21 --> O24
  O4 --> O9
  O5 --> O9
  O5 --> O8
  O22 --> O7
  O9 --> O16
  O11 --> O19
  S10 --> O19
```

### 7.3 GoliathApp prerequisites (G1–G8, David in GoliathApp)

These are **not** GoliathOmics work. They are generic GoliathApp changes that David makes (or approves) in
GoliathApp first; Omics then pins the GoliathApp commit that contains them. A coding agent working in this
repository must not implement them here. Until each lands, the dependent Omics item either waits or uses
the stated fallback.

| # | GoliathApp change (generic, no child-app names) | Why | Blocks | Omics fallback until then |
|---|---|---|---|---|
| G1 | Encrypt `restricted` fields on every write path and decrypt on authorized reads (platform host bridge and gateway), using `field-encryption.ts` / `goliath_app/security/envelope.py`; derive `Label` without restricted values | Today the trigger rejects plaintext but nothing encrypts (`platform_key_management.sql:194-254`) | O11 encryption part, O18 | Use `sensitive`, never `restricted` (guardrail 10) |
| G2 | A storage grant issuer: for a leased task, issue a presigned URL (or provider-scoped expiring credential) for one object key or prefix and operation, and record the grant; resolves the `credential_ref` that `storage_expand.py` now emits | W13 stripped keys from payloads but nothing replaces them | S3; removal of long-lived pod keys | Keep current credential source (V1 result), report every access to the storage ledger |
| G3 | A `storage_object` purpose for `portal.data_key` (`purpose` CHECK at `platform_key_management.sql:24-25`) and a gateway RPC that releases an unwrapped data key only to the worker holding the task lease, with a key-release ledger | Client-side file encryption needs per-subject keys outside Meta fields | S4, S8 option (b), S10 shred path | No client-side encryption; S8 option (a) |
| G4 | Record returned object IDs in `portal.access_audit` for `sp_run_semantic_request` (today `'{}'::integer[]`, `platform_access_audit.sql:577`) | Breach scoping by subject | O13 acceptance | Omics function targets append their own `portal.access_audit` row with IDs via a GoliathApp-provided helper, if David exposes one; otherwise O13 ships class-level audit and records the gap |
| G5 | W17 output policy checks nested objects, `anyOf` and untyped fields; W16 detail allow-list tightened or detail removed | Today both are top-level only and admit names and dates | Nothing hard; O4 and O9 cover it in Omics | O4 removes `stdout_tail`, closes `domainSample`, sends no detail |
| G6 | Bound `object_key` and `bucket_or_container` (length and character set) in `wf.sp_worker_record_storage_access` and `portal.sp_session_storage_access_record`; require a permission for portal storage records; check that `node_execution_id` is leased to the reporting worker | Self-reported, unbounded, append-only ledger | Real data on any store | O5/O8 key pattern enforced in the worker before reporting |
| G7 | An external anchor writer (parent D8): push `portal.fn_ledger_checkpoint()` output to retention-locked storage or a timestamp authority on a schedule, as the schema owner | Anchors are in the same database today | Defence against the database owner rewriting ledgers | Operator runs the owner-only anchor procs and stores the checkpoint outside the database by hand |
| G8 | A production `platform/KeyProvider` that is not Azure (parent D5 is open and excludes Azure; `provider_kind` allows only `local` and `azure_key_vault`) | No production key provider exists | G1 and G3 in production, O18 | None: no restricted fields and no client-side encryption in production |

### 7.4 Phase 0 — verify first, then pin

**V1. Verify the storage credential source of production workers** — size S. Depends on: nothing.

- **Goal:** know whether production and test workers get storage credentials from cfg-expanded task
  payloads (which become `credential_ref` without keys after O0) or from node-local secrets.
- **Touch (read only):** `workflow_engine/ops/storage_profile.py`, `packages/methyldomain/methyl_domain/storage_secrets.py:223-292`,
  `packages/methyldomain/methyl_domain/fastq_storage.py`, `workers/methyl_worker/fastq_source.py`,
  `workers/methyl_worker/sample_archive.py`, `deploy/runpod/upsert_worker_template.py:55-67`,
  `deploy/runpod/README.md`, `scripts/write_worker_env.sh`, `deploy/targets/*.json`.
- **Do:** trace each storage client builder back to where its credentials come from, for FASTQ sources,
  archive destinations and H5 upload. Do not read or print any secret value.
- **Acceptance:** a short table added to O0's PR description and to `docs/deploy-targets.md`: per
  storage role (FASTQ source, archive, long-term, H5), the credential source (`task payload` /
  `node env` / `vault ref`) and whether it breaks with `credential_ref`.
- **Tests:** none (investigation). If a code path depends on concrete keys in payloads, O0 must handle it.
- **Out of scope:** changing the credential source (that is S3, after G2).

**V2. Verify whether RunPod restarts re-use enrollment tokens** — size S. Depends on: nothing.

- **Goal:** know whether a restarted or replaced pod calls `POST /v1/workers/enroll` again with the same
  enrollment token, which GoliathApp now refuses (single-use, 24-hour expiry).
- **Touch (read only):** `scripts/provision_worker_node.sh` (`do_enroll`, `enroll_registration_sql`),
  `scripts/test_enroll_wait.sh`, `deploy/runpod/goliath-worker-start.sh`, `deploy/runpod/goliath-worker-bootstrap.sh`,
  `deploy/runpod/template-start-command.sh`, `workers/methyl_worker/__main__.py` (`enroll`),
  `workers/methyl_worker/client.py`, `docs/operators/release.md`.
- **Do:** determine whether the worker keeps its identity token on persistent storage
  (`/etc/methyl/worker-token`, see `scripts/verify_e2e_node.sh:77-82`) across restarts, or re-enrolls.
- **Acceptance:** a written answer in O0's PR description and `docs/operators/release.md`: "restart re-uses
  the stored identity token" or "restart re-enrolls; operator must pre-register a fresh enrollment".
- **Tests:** none (investigation). If restarts re-enroll, O0 adds the operator step and a test in
  `scripts/test_enroll_wait.sh` for the refused-reuse message.
- **Out of scope:** changing GoliathApp enrollment rules.

**O0. Pin GoliathApp `b76ee22` or later and fix compatibility** — size M. Depends on: V1, V2.

- **Goal:** GoliathOmics CI and releases run on GoliathApp `b76ee22228e5bec08be05630d7827dd23747c27f`
  (or a later `main` commit David names), with every behaviour change in section 1.6 handled and no
  control weakened.
- **Touch:**
  - `.goliath/goliathapp_portal_baseline.ref` (the full SHA); `workflow_engine/tests/test_portal_host_package.py`
    if it asserts the ref; `docs/architecture/database-population.md` (the baseline mention at line 195).
  - Output schemas: the Pydantic task models under `workers/methyl_worker/task_models/` and the other
    action packages that feed `schemas/actions/catalog.json`; regenerate with `goliath-export-action-schemas
    -o schemas/actions/catalog.json` (see `scripts/refresh_sample_prep_test_bed.sh:66`).
  - Error paths: `workers/methyl_worker/runner.py:241-272`, `workers/methyl_worker/execution_handle.py`,
    `workers/methyl_worker/task_validation.py`, `workers/methyl_worker/client.py:424-440`.
  - Error codes: a new `database/schema/23_omics_worker_error_codes.sql` (or the next free number), listed in
    `scripts/domain_schema_order.sh`.
  - Deploy: `deploy/targets/goliath-test.json` (`sslmode`), `scripts/deploy_target.sh:417,919`,
    `scripts/test_deploy_target.sh`, `deploy/env/gateway.env.example`, `deploy/env/gateway.security.env.example`,
    `docs/deploy-targets.md`, `docs/operators/release.md`.
- **Do:**
  1. Bump the ref. Run the full `pr.yml` job set locally or in CI and collect every failure.
  2. **Output schemas (W17):** give every top-level string output field a bound: `pattern` for codes and
     versions (for example `schema_version`), `maxLength` for paths (`qcPath`, `outputDir`, `remotePrefix`),
     `enum` for statuses and modes. Do not add exemptions (GoliathApp owns that file).
  3. **Error codes (W16):** either map the worker's codes to the platform codes GoliathApp seeds in
     `wf.error_code_catalog` (`-3 INPUT_VALIDATION_FAILED` for 4001, `-6 CANCELLED` for 4099, `-1
     GENERIC_TASK_FAILURE` for the catch-all) or register 4001 and 4099 in the new schema file with
     `INSERT ... ON CONFLICT (error_code) DO NOTHING`, the same idempotent pattern GoliathApp uses
     (`platform_worker_hardening.sql:27-37`). Prefer the mapping; choose registration only if something
     downstream depends on 4001/4099 (search first).
  4. **Failure paths:** all three paths in `runner.py` send a registered code and **no detail text**; the
     exception text goes only to the worker-local log. The catch-all path calls `fail_task` with the generic
     code instead of `submit_result({"error": ...})`.
  5. **IP bind (W18):** document per deploy target how `allowed_source_cidrs` is set for its cluster, or that
     the cluster uses the step-up opt-out (`portal.sp_session_set_cluster_ip_bind_opt_out`, OD16). Keep
     `GATEWAY_WORKER_IP_BIND` unset or `1`.
  6. **Credentials:** act on V1. If any path relies on concrete keys in cfg-expanded payloads, make
     `resolve_secret_payload` fail with a clear error for `authMode: credential_ref` ("no issuer yet; see G2")
     and keep the existing node-local source; never re-embed keys in payloads.
  7. **Enrollment:** act on V2.
  8. **TLS:** set `sslmode` to `verify-full` with a CA bundle in `deploy/targets/goliath-test.json` and the
     `scripts/deploy_target.sh` defaults (the scripts listed in O2 can follow in O2).
  9. **Entra flag:** delete the commented `GATEWAY_REQUIRE_ENTRA` lines from the env examples and note that
     GoliathApp refuses to start if it is set.
  10. **Docs:** update `docs/architecture/database-population.md` with the new GoliathApp `platform_*.sql`
      files now applied by `apply_schema.sh` (mfa assurance, step-up, access audit, break-glass, security
      incident, key management, retention shredding, ledger anchors, worker hardening, restore drill), that
      re-apply is safe since `c43448d`, and where the Omics error-code file sits in the order.
- **Acceptance:**
  - `.github/workflows/pr.yml` is green on the PR with the new pin, including
    `goliath-export-action-schemas --check schemas/actions/catalog.json` with zero policy violations.
  - GoliathApp `apply_schema.sh` followed by `scripts/apply_domain_schema.sh` runs **twice** on the CI database
    without error (add the second run to the schema-apply test).
  - A worker test raises an exception whose message contains a planted synthetic identifier
    (`TST-PLANTED-NAME`); the `fail_task` body contains only a registered code and no detail.
  - `scripts/test_deploy_target.sh` asserts `sslmode=verify-full` for `goliath-test`.
  - The V1 and V2 answers are in `docs/deploy-targets.md` and `docs/operators/release.md`.
- **Tests:** update `workers/tests/test_worker_runner.py` and `workers/tests/test_action_control.py`
  (codes, no detail, catch-all uses `fail_task`); add a test that the exported catalog passes
  `goliath_app.actions.output_schema_policy.check_catalog_output_policy`; extend
  `workflow_engine/tests/test_omics_pg_schema_apply.py` with the double apply; run `python -m pytest workers/tests -q`,
  the schema/Meta test list at `pr.yml:335`, `pyrefly check` and `scripts/test_deploy_target.sh`.
- **Out of scope:** removing `stdout_tail` and closing `domainSample` (O4); TLS in the other scripts (O2);
  changing where credentials come from (S3); any change to GoliathApp.

### 7.5 Phase A — hygiene

**O2. Verified database TLS everywhere** — size S. Depends on: O0.

- **Goal:** every Omics script and profile verifies the database certificate.
- **Touch:** `scripts/apply_domain_schema.sh:27` (default `prefer`), `scripts/import_ena_public_samples.py:56`,
  `scripts/sync_cfg_profiles_and_action_catalog.py:74-78`, `deploy/targets/*.json`, `scripts/deploy_target.sh`,
  `docs/architecture/database-population.md`.
- **Do:** default to `verify-full`; accept `verify-ca`; refuse `disable`, `allow`, `prefer` and `require` with a
  clear message; pass a CA bundle path (`PGSSLROOTCERT`).
- **Acceptance:** each script refuses each weak mode and accepts `verify-full`; CI (which already runs
  PostgreSQL with TLS, `pr.yml` "Enable TLS on the PostgreSQL service") still passes.
- **Tests:** per-script accepted/refused-mode tests (for example in `tests/test_import_ena_public_samples.py`
  and a new `scripts/test_apply_domain_schema_tls.sh` or Python equivalent); `scripts/test_deploy_target.sh`.
- **Out of scope:** the platform host and GoliathApp clients (already `verify-full` via W3).

**O4. Worker output allow-list and code-only errors** — size M. Depends on: O0.

- **Goal:** nothing free-text leaves the worker in a result or error.
- **Touch:** `workers/methyl_worker/task_models/base.py:12-30` (`stdout_tail`, `domainSample: Any`),
  `workers/methyl_worker/collectors.py:86,100,392,441`, `workers/methyl_worker/sample_archive.py:369`
  (`reject_reason`), `workers/methyl_worker/action_run_log.py`, `schemas/actions/catalog.json`.
- **Do:** remove `stdout_tail` from `ActionOutputBase` and the collectors (tool output stays in the
  worker-local log); replace `domainSample: Any` with a closed typed model whose strings all carry
  `pattern`, `enum` or `max_length`; turn `reject_reason` into an enum code. GoliathApp's W17 check sees
  only top-level fields, so enforce closure in the Omics models themselves (`extra="forbid"` on every
  nested model, no `Any`).
- **Acceptance:** an exception or tool output containing a planted synthetic identifier never appears in a
  submitted payload or manifest; a repository test walks every exported output schema **recursively** and
  fails on any open object, untyped field or unbounded string.
- **Tests:** new `workers/tests/test_output_closure.py` (recursive schema walk over
  `schemas/actions/catalog.json`); update `workers/tests/test_collectors_manifest.py`,
  `workers/tests/test_golden_task_outputs.py` and the golden fixtures.
- **Out of scope:** the egress check (O9); GoliathApp's policy (G5).

**S2. TLS-only storage and gateway endpoints in the Omics worker** — size S. Depends on: O0.

- **Goal:** the Omics worker never talks to the gateway or storage over plain HTTP. GoliathApp's W4 covers
  only `goliath_worker`, not this repository's worker client.
- **Touch:** `workers/methyl_worker/platform_env.py:60` (default `http://localhost:8080/v1`),
  `workers/methyl_worker/client.py:78-130` (CA pinning), `packages/methyldomain/methyl_domain/platform_storage.py:24-30`
  (`normalize_s3_endpoint_url` accepts `http://`), the S3 and Azure client builders in
  `workers/methyl_worker/cloud_transfer.py`.
- **Do:** default the gateway URL to `https://`; refuse non-HTTPS gateway and storage URLs except loopback
  with an explicit opt-in, mirroring GoliathApp's `GOLIATH_ALLOW_INSECURE_LOOPBACK_API=1`; certificate
  verification cannot be disabled; optional CA bundle per storage location.
- **Acceptance:** `https` accepted; `http` to a non-loopback host refused for gateway and storage; loopback
  `http` refused unless the opt-in is set.
- **Tests:** `workers/tests/test_platform_env.py`, `workers/tests/test_client.py`, `workers/tests/test_cloud_transfer.py`.
- **Out of scope:** brokered credentials (S3).

**O1. Gateway runs as `goliath_gateway`, never the database owner** — size M. Depends on: O0.

- **Goal:** least-privilege gateway login on every target.
- **Touch:** `deploy/targets/goliath-test.json:22` (`gateway.db_login` = `owner`), `scripts/deploy_target.sh:442-473`,
  `docs/deploy-targets.md:64` (the stated DDL reason), `scripts/test_deploy_target.sh`.
- **Do:** find the runtime DDL the gateway performs and move it into schema apply (which keeps running as
  the owner); set `gateway.db_login` to the gateway role in every profile; `deploy_target.sh` refuses `owner`
  for any target marked as holding real data.
- **Acceptance:** the deploy dry-run test shows the gateway role; CI runs the SamplePrep fixture with the
  gateway as `goliath_gateway`; `owner` on a real-data target fails with a clear message.
- **Tests:** `scripts/test_deploy_target.sh`; the existing SamplePrep CI fixture.
- **Out of scope:** GoliathApp role definitions (`database_gateway_roles.sql`).

**O3. CI security scanning** — size S. Depends on: O0.

- **Goal:** Omics CI matches GoliathApp's W1 and adds what neither repository has yet.
- **Touch:** new `.github/workflows/security.yml`, `.github/dependabot.yml`, `.github/security-exceptions.json`,
  a copy or wrapper of GoliathApp's `scripts/ci/security_audit.py` format; `.github/workflows/release.yml`
  for the SBOM.
- **Do:** pip-audit for every Python package in this repository, Dependabot for pip, Docker and GitHub
  Actions, time-bounded UTC exceptions in the same JSON format, CodeQL for Python, a CycloneDX SBOM per
  release bundle and worker image (partners vet what they run in Option 1). Secret-scanning push protection
  is a repository setting: list it as an owner step in the PR description.
- **Acceptance:** the workflow fails on a known-vulnerable pinned test dependency (in a test fixture, not
  the real lock files) and passes on `main`; each `goliathomics-*` release has an SBOM asset.
- **Tests:** the workflow itself; a unit test for the exception-file validator.
- **Out of scope:** fixing every reported vulnerability (separate PRs).

**O6. BAM locality as a tested control** — size S. Depends on: nothing (can run in parallel with O0).

- **Goal:** the confirmed control "BAMs never leave the worker's internal SSD" is enforced in code, not only
  in the start script.
- **Touch:** `packages/methylutils/methyl_utils/local_align.py:26-73`, `scripts/check_local_scratch.sh:16-20,53-57`,
  `workers/methyl_worker/sample_archive.py`, `workers/methyl_worker/h5_upload.py`, the align and archive
  action metadata.
- **Do:** `local_tmp_root` refuses a root on the shared work mount (same check as `check_local_scratch.sh`);
  a pinned task that loses its worker triggers BAM clean-up on next boot regardless of age; the stale sweep
  cannot be disabled on real-data targets; scratch directory names use the code only (after O5); BAM is a
  non-exportable file kind and the archive and upload code refuses it.
- **Acceptance:** a scratch root under `/work` is refused from Python; archiving a directory containing a
  BAM refuses the BAM; a simulated crash leaves no BAM after the next boot.
- **Tests:** `workers/tests/test_local_bam_pinning.py`, `scripts/test_local_scratch.sh`, a new archive test in
  `workers/tests/`.
- **Out of scope:** encrypted scratch volumes (host-dependent; document only).

### 7.6 Phase B — codes, classification, read audit, consent

**O21. Relabel `Patients.Name` as "Patient Code"** — size S. Depends on: nothing.

- **Goal:** no screen, export or doc invites a real name.
- **Touch:** `src/goliath_omics/seed/meta_classes.py` (`omics/Patient` field `name`, around lines 95-115),
  `src/goliath_omics/semantic/catalog.py:81`, portal grid and editor labels, import mapping,
  `docs/operators/ena-public-samples.md`.
- **Do:** display label and description become "Patient Code — the institution-assigned code, never a
  person's name". The stored column and field key stay `Name` / `name` so history, the Meta backfill and the
  semantic API keep working.
- **Acceptance:** no screen, export header or doc page calls this field "Name"; the semantic catalog drift
  check passes with the new label.
- **Tests:** `tests/test_omics_meta_classes.py`, `tests/test_omics_semantic.py`, the catalog drift check.
- **Out of scope:** renaming the column (later, through the apply scripts with a compatibility view).

**O22. Validation of the patient code and `ExternalID`** — size M. Depends on: O21.

- **Goal:** values that look like identifiers are refused at every write path, including the `Label` copy.
- **Touch:** `database/schema/11_omics_meta_semantic_writes.sql:120` (Label = Name) and `:384-445`
  (`fn_semantic_patient_create` / `fn_semantic_patient_update`), sample import, a new schema file for
  `omics/IdentifierCodePolicy`, `src/goliath_omics/seed/meta_classes.py` (`omics/Institution` fields).
- **Do:** Meta `omics/IdentifierCodePolicy` with method `Validate`; typed fields on `omics/Institution`:
  `PatientCodePattern` (a pattern kind chosen from a list, with a length range; not a typed regular
  expression) and `ExternalIdPurpose` (enum `public_archive_accession`, `secondary_partner_code`,
  `not_used`). `Validate` rejects values resembling a personal name, an MRN (a long digit run or the
  institution's format), an SSN, a phone number, an email address or a date in any common format, and values
  not matching the institution's pattern. `Label` for `omics/Patient` is set from the validated code only.
  Rejections are recorded with the rule hit, never the value. Existing rows are re-checked once and failures
  listed for review (no automatic deletion).
- **Acceptance:** synthetic values of each rejected kind are refused through every write path; a conforming
  code is accepted; the purpose of `ExternalID` is documented in the operator docs.
- **Tests:** `tests/test_omics_meta_writes.py` (one case per rule), import tests.
- **Out of scope:** attestation (O23).

**O5. Coded IDs only** — size M. Depends on: O22.

- **Goal:** partner-assigned random codes are the only identifiers in paths, headers, manifests, logs, task
  payloads and object keys.
- **Touch:** `packages/methylvalidation/methyl_validation/sample_prep_planner.py:310-316`, every task model
  taking `sampleId`, `workers/methyl_worker/giraffe_runner.py:114-122,335`,
  `workers/methyl_worker/methylgrapher_wgbs_runner.py:1452-1463`, `packages/methylutils/methyl_utils/local_align.py:37-41`,
  `workers/methyl_worker/sample_archive.py:364-378`, a new shared module for code and key formats (for
  example `packages/methyldomain/methyl_domain/coded_ids.py`).
- **Do:** one format for subject and sample codes (prefix plus random base32, fixed length) and one for
  object keys (`<study code>/<UUID v4>.<kind>`); validate in the planner and every task model; use codes in
  BAM `@RG` `ID` / `SM` / `PU`, scratch names, manifests and logs; refuse free-text sample names. The storage
  upload helpers and any call to `POST /v1/workers/storage/audit` refuse non-conforming keys (guardrail 9).
- **Acceptance:** a non-conforming `sampleId` is refused before any file is touched; a test BAM header and
  scratch path contain only the code; uploading or reporting a key with a planted name is refused.
- **Tests:** `workers/tests/test_giraffe_runner.py`, `workers/tests/test_methylgrapher_wgbs.py`, planner tests in
  `packages/methylvalidation`, a new `coded_ids` unit test.
- **Out of scope:** assigning codes (the partner does, or O18 in Option 3); FASTQ renaming (O8).

**O24. Classify Omics fields and enable read audit** — size S. Depends on: O0, O21.

- **Goal:** Omics clinical fields carry GoliathApp's `Sensitivity` label and the clinical classes are
  read-audited.
- **Touch:** a new idempotent `database/schema/NN_omics_field_sensitivity.sql` listed in
  `scripts/domain_schema_order.sh` (or the field specs in `src/goliath_omics/seed/meta_classes.py`, whichever
  applies after the seed creates the fields), `docs/architecture/database-population.md`.
- **Do:** set `"Meta"."Fields"."Sensitivity" = 'sensitive'` on `omics/Patient` fields `name` (Patient Code),
  `external_id`, `year_born`, `sex`, `race`, `ethnicity`, and `omics/Sample` fields `sample_name`, `age`,
  `bmi`, `stage`; set `"Meta"."Classes"."AuditReads" = true` on `omics/Patient`, `omics/Sample` and, when they
  exist, the results classes. These are `omics/*` rows, never `platform/*` rows. **Never `restricted`**
  (guardrail 10).
- **Acceptance:** a schema test lists every clinical field with a non-`none` sensitivity and finds no
  `restricted`; an Omics semantic list call writes one `portal.access_audit` row for `omics/Patient`;
  re-running the apply is a no-op.
- **Tests:** extend `tests/test_omics_meta_classes.py` and `tests/test_omics_semantic.py`.
- **Out of scope:** encryption (G1, O11); object IDs in the audit (O13).

**O13. Read audit with object IDs** — size S. Depends on: O24. Blocked by: G4 for full acceptance.

- **Goal:** a security admin can find who read a given subject code.
- **Touch:** the semantic list and detail functions behind `omics.clinical.read`
  (`src/goliath_omics/semantic/catalog.py:296-407` and their SQL targets).
- **Do:** with G4 pinned, verify `portal.access_audit.object_ids` lists the returned object IDs for each
  Omics semantic call. Without G4, ship class-level audit from O24 and record the gap in the docs; do not
  write to `portal.access_audit` directly (GoliathApp revokes its internals from application roles).
- **Acceptance (with G4):** one entry per call with the IDs shown; filtering by object ID finds the call.
- **Tests:** extend `tests/test_omics_semantic.py`.
- **Out of scope:** reads outside the portal (workers never read clinical data).

**O12. Consent and DUA tracking per study** — size M. Depends on: nothing.

- **Goal:** no run for a study without an active DUA and consent attestation.
- **Touch:** new schema file and Meta classes, `src/goliath_omics/seed/meta_classes.py`,
  `src/goliath_omics/semantic/catalog.py`, workflow start (`docs/operators/start-sample-prep.md`).
- **Do:** Meta `omics/DataUseAgreement` (`Study`, `Counterparty` reference, `PermittedUses` enum list,
  `ReidentificationProhibited`, `LogSharingRequired`, `StartsAtUtc`, `ExpiresAtUtc`, document SHA-256,
  `Status`) and `omics/ConsentAttestation` (`Study`, subject code, `Scope` enum list, `AttestedAtUtc`,
  `WithdrawnAtUtc`; the partner holds the consent itself in Options 1–2). Methods
  `ConsentAttestation.Withdraw` (opens an O19 erasure request), `DataUseAgreement.Expire` (scheduled) and
  `Study.CheckAuthorization`, called by workflow start and by O8. Typed form fields only.
- **Acceptance:** a run for a study with an expired DUA or withdrawn consent is refused.
- **Tests:** new `tests/test_omics_consent_dua.py`.
- **Out of scope:** storing consent documents (the partner keeps them).

**O23. Institution attestation that codes are random** — size S. Depends on: O12.

- **Goal:** codes are accepted only from institutions that attest they are random (164.514(c)).
- **Touch:** new schema file and Meta class, patient creation and sample intake paths.
- **Do:** Meta `omics/InstitutionCodeAttestation` (`Institution`, `AttestedBy` (partner user), statement
  version, `CodesRandomlyAssigned`, `NotDerivedFromIdentifiers`, `MechanismNotDisclosed`, `AttestedAtUtc`,
  `ReviewDueAtUtc`, signed document SHA-256) with methods `Attest` (an electronic signature by the partner
  user), `Withdraw` and `ExpireDue`. Patient creation and sample intake for an institution without an active
  attestation are refused.
- **Acceptance:** creating a patient for an unattested institution fails with a distinct error; withdrawal
  blocks new intake and opens a review.
- **Tests:** `tests/test_omics_meta_writes.py`.
- **Out of scope:** the DUA wording (section 8).

### 7.7 Phase C — de-identification and results tier

**O10. Minimum-necessary review of clinical columns** — size S (decision record plus migration plan).
Depends on: OD3.

- **Goal:** every clinical column has an approved purpose and destination.
- **Touch:** a new decision page [Clinical minimum-necessary review (O10)](clinical-minimum-necessary.md) (`docs/security/clinical-minimum-necessary.md`),
  `database/schema/01_portal_clinical_schema.sql:119-189` (read only).
- **Do:** table per column: tier 1 only, results tier as-is, results tier generalized, or dropped. Starting
  proposal: `Patients.Name` stays as the patient code (O21–O23); `ExternalID` keeps only the purpose O22
  documents; `YearBorn` replaced by age at collection, capped at 90; `Sex`, `Race`, `Ethnicity` only if a
  study needs them; `Height` / `Weight` replaced by `BMI` unless needed; `Stage` and receptor fields kept;
  `SampleImportRow.RawJson` / `CanonicalJson` purged after import and never hold tier-1 fields. David
  approves the table.
- **Acceptance:** every clinical column has an approved destination that O7 and O11 implement.
- **Tests:** none (decision record); O7 tests enforce it.
- **Out of scope:** applying the migration (O7, O11).

**O7. Results-tier constraints and intake validator** — size M. Depends on: O10, O22.

- **Goal:** nothing that fails Safe Harbor reaches the results tier.
- **Touch:** new schema file, `portal."DiseaseFieldContract"` (`01_portal_clinical_schema.sql:42`, exposed as
  `omics/ClinicalFieldContract`), sample import.
- **Do:** add `SafeHarborCategory` (enum `year_only`, `age_capped_90`, `state_or_coarser`, `categorical`,
  `numeric_measure`, `not_allowed`) and `RequiredByStudy`; class `omics/ResultsIntake` with method
  `Validate`, called for every write to the results tier, and a gate ledger of accepted and refused batches
  (counts and reasons, no values). Schema constraints on the results tables: enums, ranges, year-only
  columns, age 0–90 (90 means 90 or older), no free-text clinical columns.
- **Acceptance:** a batch containing a full date, an age of 93, a sub-state location or a name-like value is
  refused whole; the refusal is recorded without values; all fields are typed form fields.
- **Tests:** new `tests/test_omics_results_intake.py`.
- **Out of scope:** genomic matrices (O15).

**O14. Genomic file kinds and determination record** — size S. Depends on: OD3.

- **Goal:** the platform knows which file kinds may leave the partner and under which determination.
- **Touch:** new schema file and Meta classes.
- **Do:** Meta `omics/FileKind` (FASTQ, BAM, H5, QC JSON, manifest, matrix; `IsGenomic`, `Exportable`,
  `DeterminationRequired`; BAM is never exportable) and `omics/DeidentificationDetermination` (`Basis` enum
  `expert_determination`, `safe_harbor`; `CoveredFileKinds`; `Conditions`; `DeterminedAtUtc`; `ReviewDueAtUtc`;
  document SHA-256; `Status`). Genomic kinds keep PHI-grade handling inside the platform (audited reads, no
  public sharing) even when de-identified.
- **Acceptance:** O8 and the storage code refuse a file kind not in the catalog or not covered by an active
  determination.
- **Tests:** new tests in `tests/`.
- **Out of scope:** the determination itself (an expert's document, section 8).

**O8. FASTQ and derived-file preparation** — size L. Depends on: O5, O14.

- **Goal:** anything stored outside the partner follows section 3.2: UUID v4 names, no identifiers in keys
  or metadata, rewritten read headers, allow-listed derived files, SHA-256 recorded.
- **Touch:** a new module (for example `packages/methyldomain/methyl_domain/deid_export.py`) used by a
  partner-run CLI and by `workers/methyl_worker/sample_archive.py` and `workers/methyl_worker/h5_upload.py`;
  new Meta classes `omics/ExportBatch`, `omics/IntakeBatch` and the read-only `omics/GateRecord` ledger.
- **Do:** rename each file to a random UUID v4 with the original-name map kept **only in tier 1** (the
  partner in Options 1–2; the vault in Option 3; Omics stores no map); keys `<study code>/<UUID>.<kind>`;
  provider metadata holds only the content hash and format version; FASTQ read headers rewritten to a neutral
  counter (mates keep the same counter) and the quality-line repeat emptied; QC JSON fields and H5 attributes
  checked against closed allow-lists; SHA-256 of the plaintext (and of the ciphertext once S4 exists)
  recorded in the gate record. `Admit` refuses a batch without an active DUA (O12), without a determination
  covering its file kinds (O14) or with a file it cannot parse. Every upload is reported to
  `POST /v1/workers/storage/audit` with the UUID key only.
- **Acceptance:** synthetic FASTQ, QC JSON and H5 fixtures with planted identifiers in read headers, file
  names, attributes and comments come out clean or are refused; each run writes one gate record; a worker
  task cannot claim a file without a gate record; no storage audit row contains a non-UUID key.
- **Tests:** new fixtures under `workers/tests/golden/` (synthetic only) and unit tests for each rule.
- **Out of scope:** client-side encryption (S4, blocked by G3).

**O9. Egress check** — size M. Depends on: O4, O5.

- **Goal:** a second line of defence on everything the worker sends to the gateway.
- **Touch:** `workers/methyl_worker/client.py` (every outbound call), new Meta `omics/EgressPolicy`, a
  gateway-side adapter only if GoliathApp exposes a hook (otherwise worker-side only and a G item).
- **Do:** `omics/EgressPolicy` (allowed message kinds, allowed fields per kind, code and path patterns,
  identifier deny-patterns, `Mode` enum `enforce`, `report_only`) with method `Check`, and a read-only egress
  ledger (message kind, payload SHA-256, decision, rule hit; no content). The worker client runs `Check` on
  claims, results, `fail_task`, heartbeats, enrollment, storage audit reports, Rollouts and deploy reports,
  and log shipping. Paths in payloads are code-relative only.
- **Acceptance:** a planted identifier in any outbound field is blocked and recorded.
- **Tests:** new `workers/tests/test_egress_check.py`.
- **Out of scope:** gateway-side enforcement unless GoliathApp provides a hook.

**O15. SNP-overlapping CpGs in per-CpG results** — size M. Depends on: O14.

- **Goal:** matrices entering the results tier follow the determination's SNP policy.
- **Touch:** a versioned common-variant reference asset per genome build, a new method
  `omics/CpgMatrixPolicy.Apply`, the H5 upload path.
- **Do:** mask or flag CpGs overlapping common SNPs (policy from the determination, OD15) before a matrix
  enters the results tier; refuse matrices for studies that do not need per-CpG values; record the policy
  version with each stored matrix.
- **Acceptance:** a test matrix with values at listed SNP-overlapping CpGs comes out masked or flagged per
  policy.
- **Tests:** unit tests with a tiny synthetic reference list.
- **Out of scope:** choosing the policy (OD15).

**O11. History clean-up, then field encryption** — size L. Depends on: O10, O24. Encryption part blocked by: G1, G8.

- **Goal:** no identifier-bearing plaintext remains in Omics histories before real data; encryption follows
  when GoliathApp supports it.
- **Touch:** `database/schema/20_omics_clinical_record_history.sql:33-34,76-79,119-122,157-159` (whole-row
  copies), `database/schema/10_omics_meta_clinical_classes.sql:9-24`, `database/schema/12_omics_meta_backfill_api.sql`.
- **Do now:** `omics_clinical.record_history` stops copying columns that O10 sends to tier 1 only; before any
  real data, existing **test** history holding such columns is purged through the authorized-purge path with
  tombstones (David approves; Neon backup branch first; never on the old read-only database).
- **Do after G1 and G8:** mark the fields O10 lists as needing encryption `restricted`, so
  `"Meta"."ObjValuesHistory"` holds ciphertext only.
- **Acceptance:** no tier-1 column in any Omics history; `portal.fn_ledger_verify_all()` still returns no
  rows.
- **Tests:** extend `tests/test_omics_meta_backfill.py` and the record-history tests.
- **Out of scope:** marking anything `restricted` before G1.

### 7.8 Phase D — on-prem workers (Option 1)

**O16. On-prem worker profile** — size M. Depends on: O9, S2.

- **Goal:** a deploy target for workers on partner servers using partner storage.
- **Touch:** `deploy/targets/` (new kind), `scripts/deploy_target.sh`, `scripts/provision_worker_node.sh`,
  `docs/deploy-targets.md`.
- **Do:** no RunPod secrets, keepalive, Jupyter or open `sshd`; storage through the partner's own credentials
  or workload identity, never keys held by Goliath; samples read from partner storage under code-named
  paths; HTTPS-only outbound to the gateway and release host, which the partner allow-lists; the cluster's
  `allowed_source_cidrs` set to the partner's egress range (GoliathApp IP bind is on by default); release
  bundles verified against published hashes and SBOM (O3) before install; the egress check (O9) in
  `enforce` mode cannot be turned off.
- **Acceptance:** a dry-run of the profile shows no Goliath-held storage secret and no inbound service; a
  worker with egress enforcement disabled refuses to start.
- **Tests:** `scripts/test_deploy_target.sh`.
- **Out of scope:** partner hardware (OD6).

**O17. Least-privilege, logged remote administration** — size M. Depends on: O16.

- **Goal:** every Goliath staff session on a partner worker is approved, time-boxed and recorded.
- **Touch:** new Meta `omics/RemoteAdminSession`, semantic methods, docs.
- **Do:** fields `Site`, `Operator`, `Justification`, `Scope` enum (`restart_service`, `read_service_logs`,
  `upgrade_release`, `diagnose`), `ApprovedBy` (partner user), `ApprovedAtUtc`, `StartsAtUtc`, `ExpiresAtUtc`,
  `RecordingReference` (held by the partner), `ReviewOutcome`. Methods `Request` (uses GoliathApp step-up,
  `RequiresStepUp` on the Meta method), `Approve` (partner role only; the operator cannot approve), `Close`,
  `Review`, `ExpireDue`, following the `platform/BreakGlassGrant` pattern. Access only through the partner's
  access path with partner-issued named accounts and MFA; no read access to partner storage.
- **Acceptance:** no session without partner approval; every session has a record and review; an expired
  session cannot be resumed.
- **Tests:** new tests in `tests/`.
- **Out of scope:** the partner's VPN or recording tools.

### 7.9 Phase E — external storage workstream

This workstream meets the requirement that every read and write of Goliath-held external storage is
monitored and connected securely. It applies to tier-2 (de-identified) data only. Monitoring evidence, from
strongest to weakest: provider access logs (S6, independent of the worker), grant issuance (S3, after G2),
key releases (S4, after G3), and GoliathApp's self-reported `portal.storage_access_audit` (which Omics
workers populate from O5/O8 on, but which proves only what a worker chose to report).

**S1. Storage inventory as Meta** — size S. Depends on: O0.

- **Goal:** every store is a typed object with its BAA status and capabilities.
- **Touch:** new schema file and Meta classes, `deploy/targets/*.json`, `docs/deploy-targets.md`.
- **Do:** `omics/StorageVendor` (`BaaStatus` enum `signed`, `available_not_signed`, `available_conditional`,
  `unavailable`, `unverified`; `BaaCheckedAtUtc`; evidence document SHA-256) and `omics/StorageLocation`
  (`Vendor`, `Kind` enum `s3_compatible`, `azure_blob`, `network_volume`, `container_disk`, `partner_storage`;
  `Tier`; `SupportsAccessLogs`, `SupportsObjectLock`, `SupportsScopedCredentials` with `VerifiedAtUtc`;
  endpoint; `Credential` reference to a GoliathApp `cfg.credential`). Deploy profiles reference these objects
  instead of carrying keys.
- **Acceptance:** every store in section 1.3 is an object; a tier-1 location whose vendor BAA is not `signed`
  cannot be saved.
- **Tests:** new tests in `tests/`.
- **Out of scope:** creating any cloud resource.

**S5. Integrity and immutability** — size M. Depends on: S1.

- **Goal:** tampering with stored objects is detected.
- **Touch:** `workers/methyl_worker/cloud_transfer.py:222-255`, `workers/methyl_worker/sample_archive.py:162`,
  new Meta `omics/StoredObject`.
- **Do:** `omics/StoredObject` (`Location`, UUID object key, subject code, `FileKind`, plaintext SHA-256
  (and ciphertext SHA-256 once S4 exists), size, `LockedUntilUtc`, `Status`) with methods `Register` (at
  upload), `Verify` (on read and on a schedule) and `Delete`. SHA-256 replaces MD5; object lock or immutable
  retention wherever the location supports it (verify per provider).
- **Acceptance:** a modified object fails `Verify` and opens a `platform/SecurityIncident` candidate via
  `portal.sp_session_incident_open`.
- **Tests:** `workers/tests/test_cloud_transfer.py`, new tests.
- **Out of scope:** encryption (S4).

**S3. Platform-brokered short-lived access; no long-lived keys on workers** — size L. Depends on: S1.
**Blocked by: G2.**

- **Goal:** workers hold no long-lived storage keys.
- **Touch:** `deploy/runpod/upsert_worker_template.py:61-67` (also remove `GH_TOKEN` and `CURSOR_API_KEY`
  from worker pods unless a worker step needs them), `deploy/runpod/README.md` (`secrets.env`),
  `packages/methyldomain/methyl_domain/storage_secrets.py`, the storage client builders.
- **Do (after G2):** request a grant per transfer through the GoliathApp issuer for the task's UUID keys only;
  support multipart upload for large FASTQs; report each use to `POST /v1/workers/storage/audit`. Partner
  storage in Option 1 uses partner credentials and is still reported.
- **Acceptance:** no storage secret in the worker image, template or `worker.env` (a test scans them); a grant
  is unusable after expiry or outside its key; every transfer has a grant and a storage audit row.
- **Tests:** template scan test; `workers/tests/test_fastq_source.py`, `workers/tests/test_h5_upload.py`.
- **Out of scope:** the issuer itself (G2).

**S4. Client-side encryption with platform-provided keys** — size L. Depends on: S3. **Blocked by: G3, G8.**

- **Goal:** objects at every Goliath-held store are ciphertext; every usable read needs a recorded key
  release.
- **Do (after G3, G8):** AES-256-GCM in fixed-size chunks (large FASTQs stream) under a per-subject-code
  data key (`portal.data_key.subject_ref` = the patient code, never an identifier); keys released only for
  the leased task, in memory; scratch deleted at task end; plaintext never goes to `/work`.
- **Acceptance:** objects at every store are ciphertext; a release outside the lease is refused; destroyed
  keys cannot be released.
- **Out of scope:** any Azure Key Vault (no Azure resources).

**S6. Provider access logging and ingestion** — size M per provider. Depends on: S1.

- **Goal:** independent evidence of every provider-side access.
- **Do:** `omics/ProviderLogSource` (`Location`, `Kind`, `LastIngestedAtUtc`, `ExpectedDelayMinutes`) with
  scheduled `Ingest` into an append-only provider-access ledger (requester, operation, UUID key, time,
  result; no content). Enable server-side access logging where the provider supports it, to a location
  workers cannot reach. Partner storage: the partner shares a read-only view of coded entries as a DUA term
  (`LogSharingRequired`).
- **Acceptance:** a test location's log rows ingest exactly once; a delivery gap beyond
  `ExpectedDelayMinutes` raises an alert.
- **Tests:** synthetic log files in `tests/`.
- **Out of scope:** paid logging tiers without David's approval.

**S7. Reconciliation** — size M. Depends on: S6 (and S3 once G2 exists).

- **Goal:** every provider-logged access matches a worker report (and a grant once S3 exists).
- **Do:** `omics/StorageReconciliation` (`WindowStartUtc`, `WindowEndUtc`, matched, unmatched and unused
  counts) with `Run` (scheduled) and `Escalate`. Match provider log rows against
  `portal.storage_access_audit` rows (object key, operation, time) and, later, grants. Unmatched access,
  access after expiry and missing log windows open a `platform/SecurityIncident` with evidence attached
  (`portal.sp_session_incident_attach_evidence` accepts storage-audit evidence).
- **Acceptance:** a synthetic provider access with no matching report opens an incident.
- **Tests:** new tests with synthetic rows.
- **Out of scope:** stores without provider logs (S8).

**S8. Stores that cannot log every access** — size M. Depends on: S1; OD7, OD8.

- RunPod global volume `/work`: no per-file access log; shared read-write by every pod; ignores permission
  bits (`deploy/runpod/README.md:9`). **(a) Recommended:** stop using `/work` for study data; tier-2 objects
  live only in an object store with S5–S7; workers stage to container scratch; `/work` keeps releases,
  references and caches. **(b) Compensating (needs S4, so G3 and G8):** only ciphertext on `/work`.
- myQNAPcloud: access-log support and BAA status unverified. Until verified, option (b) or replace it (OD8,
  owner to price).
- RunPod container disk: one pod, short-lived; covered by O6 clean-up.
- **Acceptance:** the chosen option is recorded on each `omics/StorageLocation`; the reconciliation report
  lists which stores are provider-logged and which are not.

**S9. Tier-2 content scan** — size S. Depends on: O5, O7, S5.

- **Do:** scheduled `omics/StoredObject.ScanMetadata` and `omics/ResultsIntake.Rescan` check object keys,
  provider metadata, manifests, log files, results rows **and the keys in `portal.storage_access_audit`**
  against the code and key formats, the Safe Harbor constraints and identifier deny-patterns; a hit opens an
  incident.
- **Acceptance:** a planted name or full date in an object key, manifest or results row is found.

**S10. Retention and deletion** — size M. Depends on: S5.

- **Do:** `omics/StorageRetentionPolicy` (`FileKind`, `Location`, retention days, `LegalHold`) with
  `PurgeExpired` and `ShredSubject`. Without S4, `ShredSubject` deletes the subject's objects (locked
  objects are deleted when the lock ends, and recorded meanwhile); with S4, it also destroys the subject's
  data key via `portal.sp_session_shred_subject`.
- **Acceptance:** after `ShredSubject`, every stored object for that subject is gone or undecryptable and the
  deletes appear in the provider log reconciled to reports.

### 7.10 Phase F — erasure and operations

**O19. Erasure compatible with append-only history** — size M. Depends on: O11, S10.

- **Goal:** honour consent withdrawal, partner instruction and retention end.
- **Do:** Meta `omics/ErasureRequest` (subject code, `Basis` enum, `RequestedAtUtc`, `ExecutedAtUtc`,
  `Status`) with `Open`, `Execute` and `Verify`. `Execute` deletes results rows and S10 objects, purges
  `omics_clinical.record_history` rows through the authorized-purge path, respects legal hold and
  electronic signatures, and calls `portal.sp_session_shred_subject` (which destroys keys only) when
  restricted fields or S4 objects exist.
- **Acceptance:** after `Execute`, reads return "shredded", objects are gone or undecryptable,
  `portal.fn_ledger_verify_all()` returns no rows, and the request cannot be deleted.
- **Out of scope:** erasure in partner systems.

**O20. Restore drill** — size S. Depends on: O19.

- **Do:** follow GoliathApp's `docs/security/backup-and-restore-runbook.md`; at step 5 run the Omics apply and
  seed scripts in order; run `portal.sp_replay_shred_ledger()` and `portal.fn_ledger_verify_all()` before
  opening; record a `platform/RestoreDrill` via `portal.sp_session_restore_drill_record`. Restore into a new
  Neon branch, never over the live or old read-only database.
- **Acceptance:** a recorded `platform/RestoreDrill` covers each Omics database; `docs/architecture/database-population.md`
  describes the restore order.

### 7.11 Phase G — identity vault (Option 3 only)

**O18. Identity vault** — size L. Depends on: O12, O24; OD4, OD5. **Blocked by: G1, G8.**

- **Do:** a separate product database registered with the platform host, on BAA-covered infrastructure,
  applied with the GoliathApp schema plus an Omics vault schema: `omics/VaultSubject` (identifier fields, all
  `restricted`), `omics/StudySubject` (`Study`, code, `AssignedAtUtc`), `omics/ReidentificationLink` and
  `omics/FileNameLink` (original name to UUID). Methods `StudySubject.Assign` (random code) and
  `ReidentificationLink.Reidentify` (step-up, justification, audited read, optionally under a break-glass
  grant).
- **Acceptance:** the results tier contains no column from the vault's identifier list (schema test);
  re-identification without step-up fails; vault backups stay on BAA-covered infrastructure.

## 8. Requirements code cannot satisfy

Owned by people, briefly (see parent section 5):

- **Healthcare privacy attorney** confirms the chosen option, Goliath's HIPAA role in it, and the DUA and
  BAA wording before real patient data flows.
- **Risk analysis and risk management plan** (164.308(a)(1)) covering every location in section 1.3 and
  the limits stated in S8; repeated on major change.
- **Policies and procedures**: access, remote administration, sanctions, incident response, contingency,
  device and media, de-identification; retained six years.
- **Security officer and privacy officer** named.
- **Workforce training** with records, including students (`GoliathOmics_Education_Addendum.md:128`).
- **Breach notification**: where Goliath is a business associate, notify the covered entity without
  unreasonable delay and within 60 days of discovery (164.410); the W10 deadline field uses that rule.
- **Agreements**: a DUA per study with re-identification prohibited (all options), including the
  institution's attestation that its patient and sample codes are random and not derived from
  identifiers (O23); the partner's BAA
  where Goliath can reach PHI (Option 1 remote admin, Options 3–4), which must permit de-identification
  where Goliath de-identifies; subcontractor BAAs with every vendor that holds PHI (Option 4, or any
  provider caught by statement 3 in section 2).
- **Expert Determination** engaged, documented and kept current for each file kind and result table that
  leaves the partner.

## 9. Open decisions for the owner

| # | Decision | Options | Affects |
|---|----------|---------|---------|
| OD1 | **PHI scope and deployment option** (answers parent D1) | Option 1 on-prem workers (preferred, cheapest) / Option 2 honest broker sends coded FASTQs / Option 3 Goliath vault / Option 4 full PHI with BAAs everywhere; may differ per partner | Everything |
| OD2 | Engage a healthcare privacy attorney to confirm the chosen model (owner to price) | Engage before the first partner agreement | Section 5 |
| OD3 | Expert Determination: who engages the expert (Goliath or partner) and its scope — FASTQ, derived files, result tables, per-CpG matrices (owner to price) | Engage now / Option 1 with no genomic data leaving the site, deferring it | O8, O10, O14, O15 |
| OD4 | Tier-1 host if Option 3 or 4 (owner to price) | Neon Scale plan with BAA / PostgreSQL on Vultr with BAA | O18 |
| OD5 | Vault shape (Option 3) | Separate product database (recommended) / whole Omics database on BAA-covered hosting | O18, O11 |
| OD6 | Partner-site hardware in Option 1 (owner to price) | Partner-supplied servers / Goliath-supplied | O16 |
| OD7 | RunPod `/work` (Options 2–3) | Stop using it for study data (recommended) / ciphertext-only (needs S4, so G3 and G8) | S8 |
| OD8 | myQNAPcloud long-term archive (BAA and logging unverified) | Ciphertext-only (needs S4) / replace with a store that has access logs and object lock (owner to price) | S8, S10 |
| OD9 | Backblaze B2 | De-identified tier-2 data only, no BAA / seek a BAA (offered to covered entities; availability to a business associate unverified) | S1 |
| OD10 | RunPod compute (Options 2–3) | De-identified data only, no BAA / BAA at a spend of at least USD 3,000 per month | S8 |
| OD11 | Cloudflare | Keep out of every PHI path / Enterprise plan with BAA if it ever fronts a PHI path | Section 1.3 |
| OD12 | Data-key granularity (parent D4, still open in GoliathApp) | Per subject code (recommended; `portal.data_key.subject_ref` = the patient code, never an identifier) / per object | S4, S10, O19 |
| OD13 | Production key provider (parent D5: open, Azure excluded) | A non-Azure key management service or hardware module added to GoliathApp (G8) / no restricted fields and no client-side encryption in production for Options 1–2 | G1, G3, S4, O11, O18 |
| OD14 | Provider log retention and reconciliation alert thresholds | — | S6, S7 |
| OD15 | SNP-overlapping CpG policy (with the expert) | Mask / flag / store per-CpG matrices only at the partner | O15 |
| OD16 | Worker IP binding for clusters without a fixed egress IP (RunPod) | Recorded step-up opt-out per cluster (`portal.sp_session_set_cluster_ip_bind_opt_out`) / move workers behind a fixed egress IP | O0, O16 |

## Related docs

- [GoliathApp enterprise security groundwork plan](https://github.com/Goliath-Research/GoliathApp/blob/b76ee22/docs/security/enterprise-security-groundwork-plan.md) — platform items W1–W19, decisions D1–D9 and rollout status
- [GoliathApp backup and restore runbook](https://github.com/Goliath-Research/GoliathApp/blob/b76ee22/docs/security/backup-and-restore-runbook.md) — W19, used by O20
- [GoliathApp history and audit](https://github.com/Goliath-Research/GoliathApp/blob/b76ee22/docs/history-and-audit.md) — ledgers, read audit, storage audit, anchoring
- [Database population (PostgreSQL)](../architecture/database-population.md) — what is applied, in which order, by which script
- [Deploy targets](../deploy-targets.md) — current storage and database profile
- [Dependency direction](../architecture/dependencies.md) — what GoliathOmics inherits from GoliathApp
- [Deployment and supervision](../regulatory/deployment-and-supervision.md) — regulatory-facing security controls
