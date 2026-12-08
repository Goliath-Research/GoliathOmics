# GoliathApp inheritance

GoliathOmics is a child application of [GoliathApp](https://goliath-research.github.io/GoliathApp/).
GoliathApp is the generic platform: RBAC, the Meta model, the workflow engine, the gateway and the
enterprise security controls (GoliathApp items W1–W19). GoliathApp knows nothing about GoliathOmics.
GoliathOmics inherits the platform at a pinned commit and adds the genomics domain on top.

This page explains **how** that inheritance works and **which security controls a child gets** from it.
Status is as of GoliathOmics `main` at `4107b6a` (2026-12-08 02:15 UTC).

## How GoliathOmics inherits GoliathApp

| Mechanism | Where | What it does |
| --- | --- | --- |
| **Pinned GoliathApp SHA** | [`.goliath/goliathapp_portal_baseline.ref`](https://github.com/Goliath-Research/GoliathOmics/blob/main/.goliath/goliathapp_portal_baseline.ref) | One full SHA, today `9d57a03290212e4241c462f9f151d712bf044f96` (GP-33; was `b76ee22`, set by O0, `4107b6a`). Platform changes reach Omics only when this pin moves. |
| **CI checkouts at the pin** | [`.github/workflows/pr.yml`](https://github.com/Goliath-Research/GoliathOmics/blob/main/.github/workflows/pr.yml) | Reads the pin, sparse-checks out GoliathApp `workflow_engine/sql_pg` (plus the compiler, gateway and `schemas/actions/output_schema_exemptions.json` where needed) and runs the Omics tests against that exact platform. |
| **Schema apply order** | GoliathApp `workflow_engine/sql_pg/apply_schema.sh`, then [`scripts/apply_domain_schema.sh`](https://github.com/Goliath-Research/GoliathOmics/blob/main/scripts/apply_domain_schema.sh) with [`scripts/domain_schema_order.sh`](https://github.com/Goliath-Research/GoliathOmics/blob/main/scripts/domain_schema_order.sh) | The platform DDL, including every security module, is applied **first**. Omics `database/schema/01_*`–`22_*` is applied after it. See [Database population](../architecture/database-population.md). |
| **Release bundle** | [Release, deploy, and enrollment](../operators/release.md) | Each release ships `goliathapp-sql/` (the pinned GoliathApp `sql_pg` scripts with `manifest.sha256`) next to the Omics schema, and records both SHAs in `wf.schema_release` and `wf.omics_schema_release`. |
| **Gateway wheel** | [`scripts/build_gateway_wheel.sh`](https://github.com/Goliath-Research/GoliathOmics/blob/main/scripts/build_gateway_wheel.sh) (`GOLIATH_APP_REF` defaults to the pin) | Builds the `goliath-gateway` wheel from the pinned GoliathApp checkout and overlays Omics `workflow_engine/ops` and `admin`. The gateway that serves Omics workers is GoliathApp's gateway. |
| **Meta subclassing** | [`database/schema/15_omics_meta_domain_classes.sql`](https://github.com/Goliath-Research/GoliathOmics/blob/main/database/schema/15_omics_meta_domain_classes.sql) | Omics classes are subclasses of platform classes, for example `omics/Patient` → `platform/Person`, `omics/Sample` → `platform/Material`, `omics/Lab` → `platform/Organization`. Class-level settings that GoliathApp resolves through the Meta class closure (such as `AuditReads`) apply to subclasses. |
| **Actions and catalog** | `workers/methyl_worker/action_catalog.py`, `omics_core.py` | Omics actions are built from GoliathApp's `ActionSpec` and registered on Omics Meta classes; the platform validates worker outputs against the published output schemas. |
| **Worker contract** | `workers/methyl_worker/client.py` | Workers enroll and talk only to the gateway over REST (`/v1/workers/enroll`, `/workers/tasks/request`, `/workers/tasks/{id}/submit`). The Omics worker uses its **own** HTTP client, not GoliathApp's `goliath_worker` client, so client-side controls that live in `goliath_worker` (GoliathApp W4 HTTPS enforcement, the storage-audit helper) do not apply to it automatically. |

GoliathOmics does not use GoliathApp device adapters.

## Which security controls a child inherits

"Automatic" means the control is active for Omics as soon as the pinned platform schema is applied.
"Opt-in" means GoliathApp provides the mechanism but the child app has to configure or call it.

| Control (GoliathApp item) | How it reaches Omics | Active for Omics today? |
| --- | --- | --- |
| IdP assurance and MFA (`platform_mfa_assurance.sql`) | Automatic for platform-host sign-in | Yes |
| Step-up authentication (`RequiresStepUp`, `GS428`) | Automatic on platform methods that require it; opt-in for Omics methods | Platform methods only |
| Field classification `Sensitivity` and class-level `AuditReads`, read audit in `portal.access_audit` (W8) | **Opt-in.** Defaults are `Sensitivity = 'none'` and `AuditReads = false` | **No.** No Omics class or field is classified yet (plan item O24). Semantic reads of Omics data are not audited. |
| Object IDs in the read audit | GoliathApp writes an empty ID list for `sp_run_semantic_request` | No (GoliathApp prerequisite G4) |
| Storage access ledger `portal.storage_access_audit` | Opt-in: the worker must report each access (`POST /v1/workers/storage/audit`). The ledger is self-reported | **No.** The Omics worker does not report storage access yet |
| Break-glass access (`platform/BreakGlassGrant`) | Automatic | Yes |
| Security incidents with breach-notification deadlines (`platform/SecurityIncident`) | Automatic | Yes |
| Key management (`platform/KeyProvider`, `platform/DataKey`) and the restricted-field trigger | Automatic schema; the trigger rejects plaintext in fields marked `restricted` | Mechanism only. Nothing encrypts on write yet (G1), and the only provider kinds are `local` (refused in production) and `azure_key_vault`; there is no non-Azure production provider (G8). Omics must not mark fields `restricted` until G1 and G8 land. |
| Retention shredding ledger (`portal.shred_ledger`) | Automatic | Yes (Omics erasure workflow O19 not built) |
| Ledger anchors (`platform/LedgerAnchor`) | Automatic schema; record and compare are run by the PostgreSQL schema owner only | Partly: anchors live in the same database; no external anchor writer yet (G7) |
| Worker error codes (`wf.error_code_catalog`) | Automatic | Yes. Omics maps failures to `-1`, `-3` and `-6` (O0) |
| Closed worker output schemas (W17) | Automatic at `wf.sp_worker_submit_result` | Top-level fields only (G5). Omics still has `stdout_tail` and an untyped `domainSample` in its output base model (O4) |
| Single-use, 24-hour worker enrollments (W18) | Automatic | Yes. RunPod restart re-enrollment documented (V2) |
| Worker IP binding, on by default (W18) | Automatic; fails closed unless the cluster has `allowed_source_cidrs` or an audited opt-out | Yes. The `goliath` RunPod pool needs the audited opt-out (OD16), documented in [Deploy targets](../deploy-targets.md#worker-ip-binding-w18) |
| Verified database TLS (W3) | Platform clients use `verify-full`; Omics deploy profiles must set it | `goliath-test` and `scripts/deploy_target.sh` default to `verify-full` (O0). Other Omics scripts still default to `prefer` or `require` (O2) |
| Gateway database login | Child deploy profile chooses it | **No.** `deploy/targets/goliath-test.json` still uses `gateway.db_login = owner` (O1) |
| Storage credentials as `credential_ref` (W13) | Automatic in `cfg.storage_profile` expansion | Fails closed: there is no issuer yet (G2), so Omics raises a clear error for `credential_ref`. See [storage credential sources](../deploy-targets.md#storage-credential-sources-v1) |
| Restore drills (`platform/RestoreDrill`) | Automatic | Yes (Omics drill O20 not built) |
| CI security scanning (W1) | **Not inherited.** It runs in GoliathApp CI only | No (O3) |

## GoliathApp commits after the pin

GoliathApp `main` is at `6087658` (2026-12-08 00:04 UTC), one commit after the pin. It:

- removed the Azure recommendation from the local-provider production error (`key-provider.ts`,
  `goliath_app/security/key_providers.py`),
- states in the backup and restore runbook that the anchor compare runs as the schema owner, and
- stops registering Meta methods that pointed at the owner-only anchor functions
  (`platform_ledger_anchors.sql`).

It does not add a production key provider or change any other control above. Omics picks these up at its
next pin bump.

## What a child app must do itself

1. Classify its fields and switch on read audit for classes that hold personal data (O24).
2. Report every storage access to the storage ledger from its own worker.
3. Run its gateway as the gateway role, not the database owner (O1).
4. Close its own output models and keep free text out of results and errors (O4); the platform check is
   top-level only.
5. Enforce HTTPS for gateway and storage endpoints in its own worker client (S2).
6. Add its own CI security scanning (O3).

Status of each item: [HIPAA implementation status](hipaa-status.md).
