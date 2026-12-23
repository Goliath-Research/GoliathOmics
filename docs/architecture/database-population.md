# Populating the PostgreSQL database (GoliathApp + GoliathOmics)

This guide explains **how to apply and populate** the workflow database for GoliathOmics: which SQL and scripts belong to **GoliathApp** (platform), which belong to **Omics** (genomics product), and the **order** in which they run. It focuses on **checked-in** scripts and **PostgreSQL / psql**; it does not replace GoliathApp’s own platform adoption docs (see [Cross-links](#cross-links)).

**Scope boundaries**

- **GoliathApp** owns portal shell, engine DDL (`wf`), RBAC/session procedures, cfg repository APIs, semantic registry tables, and the **per-release** `workflow_engine/sql_pg` ordered bundle. Omics does **not** copy or redefine that framework here.
- **GoliathOmics** owns clinical/domain DDL under `database/schema/`, genomics cfg seeds (analytes, profiles), ActionSpec registration for omics handlers, DomainProgram deployment, and operator SQL such as [`workflow_engine/sql_pg/enqueue_sample_prep_test_start.sql`](../../workflow_engine/sql_pg/enqueue_sample_prep_test_start.sql) for test study starts ([Start a SamplePrep instance](../operators/start-sample-prep.md)).
- **Workers** use the gateway; they do not open raw database connections. Only **admin** roles (or automation running deploy/schema scripts) should run the steps below.

---

## App pin vs Omics pin (they are not the same commit)

A production-shaped database must be consistent with **one MethylPipeline / GoliathOmics release**, which carries two versioned bundles:

| Bundle | Source | Recorded in DB |
|--------|--------|----------------|
| **goliathapp-sql** | GoliathApp `workflow_engine/sql_pg` at build time | `wf.schema_release.goliathapp_sha` (via [`scripts/apply_goliathapp_schema.sh`](../../scripts/apply_goliathapp_schema.sh)) |
| **omics-sql** | This repo `workflow_engine/sql_pg` (order from `apply_schema.sh`) | `wf.omics_schema_release.omics_sha` (via [`scripts/apply_omics_schema.sh`](../../scripts/apply_omics_schema.sh)) |

The **default GoliathApp git pin** for building the gateway wheel and SQL bundle locally is `GOLIATH_APP_REF` in [`scripts/build_gateway_wheel.sh`](../../scripts/build_gateway_wheel.sh). That default is a **convenience for builds**; your **release** may have been built with a different SHA. **Always** read `goliathapp-sql/source.json` and `omics-sql/source.json` inside the unpacked release (or CI artifact) and compare to `wf.schema_release` / `wf.omics_schema_release`. The platform `main` branch and the pin bundled into your release are **not** guaranteed to match.

**Compatibility rule:** Apply **exactly** the `goliathapp-sql` and `omics-sql` directories that shipped with **the same** release tree you intend to run (same `manifest.json` version). Mixing App `main` with an older Omics release (or the reverse) is unsupported and will break FKs, procedures, or catalog rows.

---

## Conceptual layers: schema vs reference data vs runtime

| Layer | What it is | Examples |
|-------|------------|----------|
| **Platform + domain DDL** | `CREATE SCHEMA`, tables, types, `portal.sp_*` shells | GoliathApp bundle → Omics `database/schema/*.sql` (via bundle order) |
| **One-time migrations** | Upgrade paths **not** in the default apply list | [`workflow_engine/sql_pg/migrations/`](../../workflow_engine/sql_pg/migrations/) (run only when preconditions match) |
| **Reference config (cfg)** | Analytes, pipeline profiles, assay procedures | [`scripts/sync_cfg_profiles_and_action_catalog.py`](../../scripts/sync_cfg_profiles_and_action_catalog.py) (uses `cfg.cfg_repo_upsert` / `cfg.cfg_repo_publish`), [`scripts/deploy_process_pack_catalog.sh`](../../scripts/deploy_process_pack_catalog.sh) |
| **Action catalog + workflows** | `wf.workflow_action`, compiled DomainPrograms → `wf.workflow_def` / `wf.workflow_version` | [`workflow_engine/sql_pg/seed_action_catalog.py`](../../workflow_engine/sql_pg/seed_action_catalog.py), [`scripts/deploy_workflow_definitions.sh`](../../scripts/deploy_workflow_definitions.sh) |
| **Semantic / Meta / Nav (when used)** | Registry rows, Meta classes, nav tree | `goliath-omics-seed-*` CLIs ([semantic layer](semantic-layer.md)) |
| **Tenant / org / admin** | Organizations, roles, gateway passwords | GoliathApp DDL + [`scripts/apply_gateway_db_roles.sh`](../../scripts/apply_gateway_db_roles.sh); portal provisioning is platform-specific |
| **Demo / test-bed** | Synthetic wf rows, test token fixture | [`workflow_engine/sql_pg/deploy_test_bed.sh`](../../workflow_engine/sql_pg/deploy_test_bed.sh) (guardrails; not production) |
| **Operational study data** | Studies, samples, queue rows | Normal portal/API paths; **test study enqueue** uses SQL in Omics ([study start SQL](#study-start-request-queue-omics-sql)) |

---

## Mandatory vs optional population (runtime)

These are the **minimum** rows and definitions needed so a **study can enqueue** a SamplePrep-shaped start (SQL inserts `cfg.study_start_request`) and the database holds **consistent FK targets** for cfg documents and workflow graphs. Optional layers are real product features but not required for that narrow path.

| Category | Mandatory for minimal path | Optional / environment-specific |
|----------|---------------------------|----------------------------------|
| **Schema (App + Omics)** | `apply_goliathapp_schema.sh`, `apply_omics_schema.sh` | One-off `migrations/` scripts when upgrading legacy DBs |
| **Gateway role passwords** | Required in real deployments that use `goliath_gateway` / `goliath_portal` | Skippable on disposable trust-local clusters with admin-only access |
| **Cfg repository documents** | `sync_cfg_profiles_and_action_catalog.py` — analytes, pipeline profiles, assay procedures via `cfg.cfg_repo_*` | Extra profiles beyond git, or alternate sync via `deploy_process_pack_catalog.sh` |
| **Action catalog (`wf.workflow_action`)** | `seed_action_catalog.py --use-db` after cfg APIs exist | Re-invocation is idempotent for unchanged specs |
| **DomainPrograms (compiled graphs)** | `deploy_workflow_definitions.sh` — deploys SamplePrep, remediation, study lifecycle (and optional RNA/proteomics when fixtures ship) | Additional programs not in default fixture set |
| **Minimal domain inputs** | At least one `cfg.study` (+ related rows) that `enqueue_sample_prep_test_start.sql` references; see [`docs/examples/sql/minimal_study_for_sample_prep_enqueue.sql`](../examples/sql/minimal_study_for_sample_prep_enqueue.sql) | Full clinical/org/RBAC/nav population |
| **Semantic / Meta / Nav** | — | `goliath-omics-seed-*` per [semantic layer](semantic-layer.md) (also applies Phase B O21/O24/O13 Patient Code label, field sensitivity `'sensitive'` + O11 G1 `'restricted'` on `omics/Patient.external_id` and `year_born` and `omics/Sample` quasi-identifiers, `AuditReads`, and `audit_object_id_key` alongside `database/schema/23_*`–`39_*` applied by `apply_domain_schema.sh` / `apply_omics_schema.sh`, including Phase C O7/O14/O8/O9/O15/O11, Phase D O17, Phase E S1–S10, Phase F O19 `omics/ErasureRequest`, PR-E `38_omics_storage_endpoint_hardening.sql` extending `omics/StorageLocation` with TLS/path-style/PHI key-provider enforcement via `omics_clinical.sp_storage_location_configure_hardening(...)`, and PR-F `39_omics_stored_object_reencryption.sql` extending `omics/StoredObject` with `SUPERSEDED` status, `superseded_by_object_id`, `superseded_at_utc`, `key_provider_ref`, and `omics_clinical.sp_stored_object_mark_superseded(...)` with no new `platform/*` classes) |
| **Workers / pods** | — | Not part of DB population; drain executes study starts |

**App-inherited vs Omics-specific:** DDL and `cfg.cfg_repo_*` / `portal.sp_*` procedures come from the **GoliathApp** bundle. Omics adds domain schema, git-authored cfg JSON (under `workflow_engine/domain/`), omics `ActionSpec` seeds, compiled program fixtures consumed by `deploy_workflow_definitions.sh`, and operator SQL for test enqueue.

**Python prerequisite for `seed_action_catalog.py`:** the seed imports [`workers/methyl_worker/task_models`](../../workers/methyl_worker/task_models/__init__.py) (step-override models), which depend on editable installs of **`methylutils`, `methyl-domain`, `methyl-detector`, `methyl_mapper`, `methyl_enricher`, `methyl-disease-progression`, `methyl_classifier`** from `packages/` (same monorepo layout as workers). Importing `methylutils` pulls optional **`psutil`** (used by `methyl_utils.memory_manager`); ensure it is installed if you are not using Poetry’s optional groups. The disposable smoke script installs **`psutil`** explicitly. A full developer environment typically uses the workers `pyproject.toml` or an equivalent resolved set.

---

## End-to-end order (target state)

Apply **schema** first (ledgered, once per release), then **gateway role passwords** when used, then **cfg sync** so `cfg.*` documents exist before workflow compilation references them, then **ActionSpec seed**, then **DomainProgram deploy**. The diagram matches [`docs/architecture/semantic-layer.md`](semantic-layer.md).

```mermaid
flowchart TB
  subgraph pin["Release bundle"]
    GA["goliathapp-sql\n(GoliathApp ordered scripts)"]
    OM["omics-sql\n(Omics ordered scripts)"]
  end

  A["apply_goliathapp_schema.sh"] --> B["apply_omics_schema.sh"]
  GA --> A
  OM --> B

  subgraph opt_mig["Optional (upgrade only)"]
    M["Omics migrations/\n(e.g. P1b cutover)"]
  end
  M -.->|"run before first P1b apply on legacy DB"| A

  B --> R["apply_gateway_db_roles.sh\n(env: role passwords)"]
  R --> C["sync_cfg_profiles_and_action_catalog.py\n(--skip-seed or omit)"]
  C --> S["seed_action_catalog.py --use-db"]
  S --> W["deploy_workflow_definitions.sh"]

  subgraph opt_seed["Optional product seeds"]
    SEM["goliath-omics-seed-*\n(semantic / meta / nav)"]
  end
  B -.-> SEM
```

**Idempotency:** `apply_goliathapp_schema.sh` and `apply_omics_schema.sh` record releases in `wf.schema_release` and `wf.omics_schema_release`. Re-running the **same** release is a **no-op** unless you pass `--force` / `GOLIATH_SCHEMA_FORCE` (see scripts’ help). Failed applies roll back the **whole** transaction and do **not** record the release.

---

## Prerequisites

### Tooling

- **PostgreSQL** server (supported version per release notes) and **psql** client.
- **jq** (required by the apply scripts for `manifest.json` / bundle metadata).
- Python **3** with repo venv when running seed/sync/deploy scripts (see individual script headers).

### Extensions and privileges

- Omics Meta-related DDL may require **`pgcrypto`** (`CREATE EXTENSION IF NOT EXISTS pgcrypto;` appears in domain scripts — see `database/schema/10_omics_meta_clinical_classes.sql`).
- Schema apply typically runs as a **database owner** or superuser. Least-privilege **`goliath_gateway`** / **`goliath_portal`** roles are created in GoliathApp’s `database_gateway_roles.sql` and are meant for **runtime** services, not for applying DDL ([semantic layer](semantic-layer.md#database-roles-goliath_portal-and-goliath_gateway)).

### Environment variables (names only)

Scripts use **libpq** conventions: `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `PGPASSWORD`, `PGSSLMODE`, `PGSSLROOTCERT` (never log values). All Omics database scripts default `PGSSLMODE` to `verify-full`, accept `verify-ca`, and refuse weak modes (`disable`, `allow`, `prefer`, `require`). When `PGSSLROOTCERT` is unset, scripts pass `/etc/ssl/certs/ca-certificates.crt` when present. Gateway-oriented tools may use `GOLIATH_DATABASE_URL` / `WF_DATABASE_URL` ([GoliathApp extension](../goliathapp-extension.md)).

---

## Path A — Release-shaped apply (recommended for “what production does”)

Use the **`goliathapp-sql/`** and **`omics-sql/`** trees that ship inside an unpacked MethylPipeline release (or a directory built by [`scripts/bundle_goliathapp_sql.py`](../../scripts/bundle_goliathapp_sql.py) / [`scripts/bundle_omics_sql.py`](../../scripts/bundle_omics_sql.py) at known SHAs).

1. **Optional:** On a database **upgraded from pre-P1b**, run the **one-time** migration [`workflow_engine/sql_pg/migrations/20261023_semantic_p1b_organization_cutover.sql`](../../workflow_engine/sql_pg/migrations/20261023_semantic_p1b_organization_cutover.sql) **before** the first P1b-aligned apply (see [Semantic layer — organization tenancy](semantic-layer.md#organization-tenancy-p1b)). Greenfield databases skip this.

2. Apply **GoliathApp** bundle (single transaction, advisory lock, `ON_ERROR_STOP` inside the script):

   ```bash
   export PGHOST=... PGPORT=5432 PGDATABASE=GoliathOmics PGUSER=... PGPASSWORD=...
   bash scripts/apply_goliathapp_schema.sh --release-dir /path/to/unpacked/release
   ```

3. Apply **Omics** bundle:

   ```bash
   bash scripts/apply_omics_schema.sh --release-dir /path/to/unpacked/release
   ```

4. Set gateway/portal role passwords (**if** your environment uses `goliath_gateway` / `goliath_portal`). [`scripts/apply_gateway_db_roles.sh`](../../scripts/apply_gateway_db_roles.sh) requires `PGHOST`, `PGDATABASE`, `PGUSER`, `PGPASSWORD` **and** at least one of `GOLIATH_GATEWAY_DB_PASSWORD`, `GOLIATH_PORTAL_DB_PASSWORD` (values come from your secret store; never commit them):

   ```bash
   export PGHOST=... PGDATABASE=... PGUSER=...
   export PGPASSWORD=...   # admin connection used only for ALTER ROLE
   export GOLIATH_GATEWAY_DB_PASSWORD=...   # new password for role goliath_gateway
   export GOLIATH_PORTAL_DB_PASSWORD=...      # optional second role
   bash scripts/apply_gateway_db_roles.sh
   ```

5. **Cfg repository documents** (analytes, pipeline profiles, assay procedures) — uses `cfg.cfg_repo_upsert` / `cfg.cfg_repo_publish` / `cfg.cfg_repo_bind_assay_procedure`. Pass **`--skip-seed`** when you will run `seed_action_catalog.py` in a separate step (recommended):

   ```bash
   python scripts/sync_cfg_profiles_and_action_catalog.py --backend postgres --skip-seed
   ```

   Alternative or complement: [`scripts/deploy_process_pack_catalog.sh`](../../scripts/deploy_process_pack_catalog.sh) with `--backend postgres --sync`. See [Config registry](../usage/19-config-registry.md).

6. **Seed ActionSpec rows** (`wf.workflow_action`):

   ```bash
   python workflow_engine/sql_pg/seed_action_catalog.py --use-db
   ```

7. **Deploy DomainPrograms** (compiled graphs to `wf.workflow_def` / `wf.workflow_version`). From a GoliathApp git checkout (not only the methyl-gateway wheel), export **`GOLIATH_APP_ROOT`** to that repo so `domain/compiler.py` can import `goliath_app` during lowering:

   ```bash
   export GOLIATH_APP_ROOT=/path/to/GoliathApp
   bash scripts/deploy_workflow_definitions.sh
   ```

8. **Optional** semantic / Meta / Nav seeds (only if your environment uses those features; see [Semantic layer](semantic-layer.md)).

**Verify ledgers** after applying both schema bundles (steps 2–3) and optionally compare SHAs to `source.json` files:

   ```bash
   psql -v ON_ERROR_STOP=1 -f docs/examples/sql/verify_schema_ledgers.sql
   ```

   This query fails until the first successful apply has created the ledger tables.

---

## Path B — Developer apply from git checkouts (no release tarball)

Use this when you have **two clones**: GoliathApp at the **same SHA** you intend to ship, and GoliathOmics at your branch.

1. **GoliathApp DDL:** From `GoliathApp/workflow_engine/sql_pg`, run the platform’s `apply_schema.sh` (same order the bundle tool parses). Use `psql -v ON_ERROR_STOP=1` as the platform does. On the pinned `b76ee22228e5bec08be05630d7827dd23747c27f` baseline (safe to re-apply since `c43448d`), `apply_schema.sh` also applies GoliathApp's enterprise security and resilience modules before `database_gateway_roles.sql`:
   - `platform_mfa_assurance.sql` (`platform/IdentityProvider`, IdP assurance evaluation)
   - `platform_step_up_auth.sql` (`RequiresStepUp` / `StepUpMaxAgeSeconds`, `GS428` enforcement)
   - `platform_access_audit.sql` (`Sensitivity`, `AuditReads`, `portal.access_audit`, `portal.storage_access_audit`)
   - `platform_break_glass.sql` (`break_glass`, `platform/BreakGlassGrant`)
   - `platform_security_incident.sql` (`platform/SecurityIncident`, breach notification deadlines)
   - `platform_key_management.sql` (`platform/KeyProvider`, `platform/DataKey`, `portal.restricted_blind_index`)
   - `platform_retention_shredding.sql` (`portal.shred_ledger`, `portal.sp_replay_shred_ledger()`)
   - `platform_ledger_anchors.sql` (`platform/LedgerAnchorTarget`, `platform/LedgerAnchor`, `portal.sp_session_ledger_anchor_*`, run by the PostgreSQL schema owner only)
   - `platform_worker_hardening.sql` (`wf.error_code_catalog`, closed output validation at `wf.sp_worker_submit_result`, single-use expiring enrollments)
   - `platform_restore_drill.sql` (`platform/RestoreDrill`, `portal.sp_session_restore_drill_record`)

   Note: `workers/methyl_worker/` maps worker failures directly to GoliathApp's seeded `wf.error_code_catalog` entries (`-1` `GENERIC_TASK_FAILURE`, `-3` `INPUT_VALIDATION_FAILED`, `-6` `CANCELLED`), so no extra Omics error-code SQL file is added to [`scripts/domain_schema_order.sh`](../../scripts/domain_schema_order.sh).

2. **Omics domain DDL:** From this repo:

   ```bash
   export PGHOST=... PGDATABASE=... PGUSER=... PGPASSWORD=...
   bash scripts/apply_domain_schema.sh
   ```

   This applies `database/schema/` in [`scripts/domain_schema_order.sh`](../../scripts/domain_schema_order.sh) order (mirror of `workflow_engine/sql_pg/apply_schema.sh`).

   **Shared platform host (optional):** after GoliathApp DDL and at least one organization scope, run GoliathApp `seed_platform_nav_tree.sql`, then apply Omics domain DDL (files **15**–**16** register `omics/*` Meta subclasses of `platform/*` and dynamic `/app/entities/omics/*` NavTree + `portal.semantic_nav_binding`; file **31** `31_omics_storage_inventory_and_integrity.sql` registers `omics/StorageVendor`, `omics/StorageLocation`, and `omics/StoredObject`; file **32** `32_omics_storage_monitoring_and_retention.sql` registers `omics/ProviderLogSource`, `omics/StorageReconciliation`, `omics/StorageRetentionPolicy`, S8 non-logging store policies, and S9 Tier-2 content scans; file **34** `34_omics_semantic_ui_phase4.sql` seeds `Meta.MetaLinks` / `portal.semantic_relation`, typed `study.request_start` action binding, `omics_clinical.fn_resolve_*_meta_id` Meta-ID relation resolvers, semantic list/start functions, and SSE `platform/EntityDashboardTemplate` bindings; file **35** `35_omics_semantic_meta_key.sql` exposes `meta_object_id`, registers `role = 'meta_key'` for the 6 legacy-keyed entities `customer`, `disease`, `patient`, `sample`, `lab_batch`, and `institution`, and resolves Meta-backed relation attributes/filters to target Meta object IDs, returning `NULL` when unmapped; file **36** `36_omics_restricted_source_columns.sql` adds non-restricted `PublicIndividualID`, enforces fail-closed G1 source encryption on `portal."Patients"."ExternalID"` and `"YearBorn"`, and preserves existing G1 ciphertexts during `sp_meta_mirror_patient`), then run `python3 -m goliath_omics.seed.meta_classes` (`goliath-omics-seed-meta-classes`) and `python3 -m goliath_omics.seed.semantic_catalog` (`goliath-omics-seed-semantic`). In addition to the semantic registry, `goliath_omics.seed.semantic_catalog` idempotently seeds the omics saved views (`platform/OperatorView`) and the **Omics operations** dashboard (`platform/Dashboard`) into `portal.operator_view`, `portal.operator_dashboard`, `portal.operator_dashboard_widget`, and their Meta sync maps (`portal.fn_operator_view_sync_meta` / `portal.fn_operator_dashboard_sync_meta`) for every existing active organization scope in `"RBAC"."Scopes"` — never inventing tenants, scopes, or users (re-run `python3 -m goliath_omics.seed.views_dashboards` or `python3 -m goliath_omics.seed.semantic_catalog` after provisioning a new organization scope). Legacy clinical rows only become editable and traversable by Meta relation ID in `/app/entities/omics/*` once mirrored into scoped Meta objects (`./scripts/omics_meta_backfill.sh <entity> --enable-dual-write`, `omics_clinical.sp_meta_mirror_study`, or entry through the UI) so `meta_object_id` and link tables (`study_meta_link`, `wf_meta_object_link`) are populated. CI pins the App baseline at [`.goliath/goliathapp_portal_baseline.ref`](../../.goliath/goliathapp_portal_baseline.ref) (`9db13b3e96e980c810f1a99ef91fc7a3d6559f81`).

3. Continue from **Path A** steps 4–8 (roles, cfg sync, `seed_action_catalog.py`, `deploy_workflow_definitions.sh`, optional semantic seeds).

**Important:** This path is easy to get wrong if the GoliathApp clone is **not** the same revision as your release pin. Prefer Path A when validating something release-shaped.

---

## Inheritance vs Omics-only extensions

| Concern | Owned by | Notes |
|---------|----------|--------|
| Portal shell, `wf` engine DDL, cfg repo API, `portal.sp_*` for platform flows | GoliathApp | Applied **first** from `goliathapp-sql` |
| Clinical tables (`portal."Customers"`, samples, …), omics clinical APIs | GoliathOmics | `database/schema/01_*` … |
| Semantic list types / clinical MVP | GoliathOmics | `08_omics_semantic_mvp.sql`, `09_portal_semantic_row_types.sql` |
| Meta-backed clinical, ActionSpec rows for omics handlers | GoliathOmics | See [Semantic layer](semantic-layer.md) |
| Portal host Meta subclasses (`omics/Sample` → `platform/Material`, …) and dynamic `/app/entities/omics/*` nav | GoliathOmics | `database/schema/15_omics_meta_domain_classes.sql`, `16_omics_portal_host_nav.sql`, `34_omics_semantic_ui_phase4.sql` (after App nav seed) |
| Study start queue (`cfg.study_start_request`, `portal.sp_request_study_start`) | GoliathApp | DDL in App bundle; **Omics documents** the SQL enqueue helper for tests |

Omics **extends** the platform (clinical schema, catalogs, programs); it does **not** re-document full GoliathApp bootstrap or tenant onboarding — follow GoliathApp’s published adoption material for that.

---

## Study start request queue (Omics SQL)

For **test / operator** starts, GoliathOmics documents **PostgreSQL** to enqueue `cfg.study_start_request` (not a platform CLI). See [Start a SamplePrep instance](../operators/start-sample-prep.md) and [`enqueue_sample_prep_test_start.sql`](../../workflow_engine/sql_pg/enqueue_sample_prep_test_start.sql). After enqueue, a **Python drain** (`methyl-study-start drain-requests` or equivalent) turns the queue row into a running instance — **SQL alone does not execute SamplePrep**.

**Honest external-data prerequisites:** `projectPath` must point at a study manifest on `/work`, `fastqStorage` must be reachable from workers, and samples must exist in cfg. Without those, drain will fail even when SQL enqueue succeeds.

---

## Optional: workflow test bed (`deploy_test_bed.sh`)

[`workflow_engine/sql_pg/deploy_test_bed.sh`](../../workflow_engine/sql_pg/deploy_test_bed.sh) seeds synthetic workflow fixtures **only** when the target looks like a test bed (or `GOLIATH_ALLOW_TEST_BED_TOKEN=1`). It is **not** a production population path. It applies `wf_*` seed scripts in a fixed order after platform DDL exists.

---

## Optional migrations (not in default bundles)

| Script | When |
|--------|------|
| [`20261023_semantic_p1b_organization_cutover.sql`](../../workflow_engine/sql_pg/migrations/20261023_semantic_p1b_organization_cutover.sql) | Legacy DB before first P1b apply |
| [`20261023_semantic_o2_worker_session_auth.sql`](../../workflow_engine/sql_pg/migrations/20261023_semantic_o2_worker_session_auth.sql) | Policy / documentation companion to GoliathApp O2 DDL |
| [`20260721_site_reference_asset_deconv_roles.sql`](../../workflow_engine/sql_pg/migrations/20260721_site_reference_asset_deconv_roles.sql) | Site-scoped reference asset / deconv roles where applicable |

Read each file’s header before running.

---

## Troubleshooting and rollback

| Symptom | What to check |
|---------|----------------|
| Apply exits non-zero | `psql` error is in stderr; **whole release transaction rolled back** — fix SQL or pin mismatch, then retry |
| `already applied` but bundle SHA differs | Compare `wf.schema_release` with `goliathapp-sql/source.json`; use deploy `--force-schema` only when intentional ([`scripts/apply_goliathapp_schema.sh`](../../scripts/apply_goliathapp_schema.sh)) |
| Missing `portal.sp_*` | GoliathApp bundle not applied or wrong pin |
| Missing omics clinical table | Omics bundle / `apply_domain_schema.sh` not applied |
| Action or workflow not found | Run `seed_action_catalog.py` and `deploy_workflow_definitions.sh` **after** schema |
| Meta / semantic features incomplete | Run documented `goliath-omics-seed-*` steps ([Semantic layer](semantic-layer.md)) |

**Rollback:** There is no generic “undo release”. Restoring from backup or applying a corrective release is the supported production approach. Meta backfill scripts document entity-level rollback in [Semantic layer — Clinical classes and semantic entities](semantic-layer.md#clinical-classes-and-semantic-entities).

---

## Omics Restore Drill Runbook (HIPAA O20)

GoliathOmics follows GoliathApp's `docs/security/backup-and-restore-runbook.md` (W19) and extends step 5 with the Omics apply and seed order so erased subjects stay permanently shredded after any backup restore.

!!! danger "Non-destructive restore rule (mandatory)"
    **NEVER** restore over a live production database or over the legacy read-only **`GoliathOmics`** database. Always restore into a **new, disposable Neon backup branch** or a **clean scratch PostgreSQL database** (named with `drill`, `scratch`, `restore`, `test`, or `branch`). [`scripts/omics_restore_drill_verify.py`](../../scripts/omics_restore_drill_verify.py) refuses `GoliathOmics`, `goliath_omics`, `goliath_prod`, `production`, `main`, and `postgres` by default.

### Official Omics restore and verification sequence

1. **Provision a disposable target:** Create a new Neon PITR branch (or a fresh scratch PostgreSQL 19 database, or PG 18.7 fallback only when a managed host does not yet support PG 19) and export verified TLS libpq settings (`PGSSLMODE=verify-full`, `PGSSLROOTCERT=/etc/ssl/certs/ca-certificates.crt`).
2. **GoliathApp platform schema & seeds (W19 steps 1–4):**
   - `bash "$GOLIATH_APP_SQL_DIR/apply_schema.sh"` (or `scripts/apply_goliathapp_schema.sh` for release bundles)
   - `python3 "$GOLIATH_APP_SQL_DIR/seed_semantic_catalog.py"`
   - `python3 "$GOLIATH_APP_SQL_DIR/seed_action_catalog.py" --use-db`
   - `psql -v ON_ERROR_STOP=1 -f "$GOLIATH_APP_SQL_DIR/seed_platform_nav_tree.sql"`
3. **GoliathOmics domain schema & seeds (W19 step 5):**
   - `bash scripts/apply_domain_schema.sh` (or `scripts/apply_omics_schema.sh` for release bundles; applies `database/schema/01_*` through `36_*` in `scripts/domain_schema_order.sh` order)
   - `python3 -m goliath_omics.seed.meta_classes`
   - `python3 -m goliath_omics.seed.semantic_catalog`
   - For full runtime population, also run `scripts/sync_cfg_profiles_and_action_catalog.py`, `workflow_engine/sql_pg/seed_action_catalog.py --use-db`, and `scripts/deploy_workflow_definitions.sh`.

---

## Encrypting Patient Restricted Fields at the Source (HIPAA O11 / G1)

`portal."Patients"."ExternalID"` and `portal."Patients"."YearBorn"` are retired legacy plaintext columns. As of `database/schema/36_omics_restricted_source_columns.sql`:

- **Fail-closed source protection:** Trigger `trg_patients_forbid_plaintext_restricted` refuses any SQL `INSERT` or `UPDATE` attempting to write non-null plaintext into `portal."Patients"."ExternalID"` or `"YearBorn"` (while allowing migration updates that set them to `NULL`). `omics_clinical.fn_semantic_patient_create` and `fn_semantic_patient_update` likewise fail closed (`GS400`, `restricted_field_requires_g1_encryption`) if non-null `external_id` or `year_born` is passed.
- **Sanctioned G1 encrypted write/read path:** Restricted values are written exclusively through GoliathApp's G1 machinery (`goliath_app.security.meta_fields.meta_obj_update_encrypted` / `goliath_omics.security.restricted_writes.write_patient_restricted_fields`), storing `$goliath_enc=v1` AES-256-GCM ciphertext envelopes in `"Meta"."ObjValues"` with per-subject DEKs (`subject_ref = Patients.Name`) wrapped by the configured `KeyProvider` (OpenBao Transit in production). Readers without `meta.restricted.read` receive `[REDACTED]` via `meta_obj_get_decrypted` (`portal.sp_session_can_decrypt_restricted`) and `NULL` from semantic list views; authorized readers decrypt through the sanctioned path. `omics_clinical.sp_meta_mirror_patient` preserves existing `$goliath_enc=v1` envelopes whenever non-restricted columns are mirrored.
- **Separate public archive ID:** Public individual identifiers (such as ENA / 1000 Genomes `HG00621`) are stored in the non-restricted column `portal."Patients"."PublicIndividualID"` and Meta field `omics/Patient.public_individual_id` (`Sensitivity = 'none'`). `scripts/import_ena_public_samples.py` writes `public_individual_id` only and refuses manifests with non-null `external_id` or `year_born`.

### Required Production Key Configuration (Prerequisite Before Migration)

Production currently has **no** `portal.data_key` rows and **no** `platform/KeyProvider` objects configured. Because both the migration and runtime restricted-field writers fail closed without a production-approved KEK (G8 refuses `LocalKeyProvider` when `GOLIATH_ENV=production`), configure OpenBao Transit **before** running the migration on production:

1. **Provision OpenBao Transit KEK:** Enable the Transit secrets engine (default mount `transit`) on the production OpenBao instance, create an `aes256-gcm96` key (default `goliath-kek`), and apply an AppRole policy granting `transit/encrypt/<key>`, `transit/decrypt/<key>`, and `transit/rewrap/<key>`.
2. **Register key provider metadata:** Record a `platform/OpenBaoKeyProvider` object in Meta for the production environment (following GoliathApp's G8 OpenBao runbook).
3. **Export OpenBao client environment variables** on the host/operator environment running the migration and portal/gateway services (secrets must live in `0600` files, never inline variables):
   - `GOLIATH_ENV=production`
   - `GOLIATH_KEY_PROVIDER=openbao`
   - `GOLIATH_OPENBAO_ADDR=https://<openbao-host>:8200`
   - `GOLIATH_OPENBAO_CACERT=/path/to/openbao-ca.pem`
   - `GOLIATH_OPENBAO_AUTH=approle`
   - `GOLIATH_OPENBAO_ROLE_ID=<approle-role-id>`
   - `GOLIATH_OPENBAO_SECRET_ID_FILE=/path/to/approle-secret-id` (`chmod 600`)
   - `GOLIATH_OPENBAO_TRANSIT_MOUNT=transit` (optional override)
   - `GOLIATH_OPENBAO_TRANSIT_KEY=goliath-kek` (optional override)
4. **RBAC permissions:** Ensure only authorized clinical roles hold `meta.restricted.read`, and obtain an active portal security-admin session token (`platform.security.admin`, `meta.object.read`, `meta.object.write`, `meta.restricted.read`) for the target organization scope in a `0600` file.

### Exact Apply and Migration Order (Rehearse on a Neon Branch First)

Always rehearse the complete sequence on a disposable **Neon branch** of the target database before applying to production:

1. **Apply Omics domain schema** (adds `PublicIndividualID`, fail-closed trigger & semantic procs, and ciphertext-preserving `sp_meta_mirror_patient`):
   ```bash
   export PGHOST=... PGPORT=5432 PGDATABASE=... PGUSER=... PGPASSWORD=...
   export PGSSLMODE=verify-full PGSSLROOTCERT=/etc/ssl/certs/ca-certificates.crt
   bash scripts/apply_domain_schema.sh
   ```
2. **Seed Meta classes & field sensitivities** (registers `omics/Patient.public_individual_id` and reaffirms `Sensitivity = 'restricted'` on `external_id` and `year_born`):
   ```bash
   python3 -m goliath_omics.seed.meta_classes
   ```
3. **Seed semantic catalog, views, and dashboards** (adds `public_individual_id` to `portal.semantic_attribute` and updates `omics.patient` schemas):
   ```bash
   python3 -m goliath_omics.seed.semantic_catalog
   ```
4. **Run the idempotent restricted-field migration** (dry-run first to inspect plaintext counts and verify OpenBao Transit KEK connectivity, then `--apply` to encrypt existing `portal."Patients"` plaintext and any legacy unencrypted live `"Meta"."ObjValues"` rows and `NULL` the legacy SQL columns):
   ```bash
   python3 scripts/migrate_patient_restricted_fields.py \
     --session-token-file /path/to/security-admin.token \
     --require-key-provider
   python3 scripts/migrate_patient_restricted_fields.py \
     --session-token-file /path/to/security-admin.token \
     --apply
   ```
   Re-running with `--apply` is a safe idempotent no-op (`patients_migrated: 0`, `live_meta_rows_migrated: 0`).
5. **Re-run the ENA public samples importer (when public ENA/1000 Genomes rows exist)** so `PublicIndividualID` (e.g. `HG00621`) is populated in place without creating duplicate patients:
   ```bash
   python3 scripts/import_ena_public_samples.py
   python3 scripts/import_ena_public_samples.py --apply
   ```
6. **Scrub legacy plaintext copies from history tables (PR-B)** — only **after** step 4 leaves zero live plaintext in both `portal."Patients"` and `"Meta"."ObjValues"` (the script fails closed on `--apply` otherwise). Dry-run first to inspect per-table plaintext counts, then `--apply` to redact `"Meta"."ObjValuesHistory"` and `omics_clinical.record_history` in place (one transaction per table, never deleting whole history rows, replacing each plaintext value with the live `$goliath_enc=v1` envelope when available or `[REDACTED]` otherwise, recomputing and verifying the H1 ledger hash chains, and recording a value-free audit row in `portal.security_admin_audit`):
   ```bash
   python3 scripts/scrub_patient_restricted_history.py \
     --session-token-file /path/to/security-admin.token
   python3 scripts/scrub_patient_restricted_history.py \
     --session-token-file /path/to/security-admin.token \
     --apply
   ```
   Re-running with `--apply` is a safe idempotent no-op (`rows_scrubbed: 0`). Because re-chaining updates `portal.ledger_head.last_hash` for any modified ledger, record a fresh external ledger checkpoint (`portal.fn_ledger_checkpoint()`) if external anchors are enabled.
7. **Verify invariants:**
   - `bash scripts/verify_omics_semantic_fields.sh` exits `0`.
   - The migration JSON report shows `patients_with_plaintext_after: 0`, `live_meta_unencrypted_after: 0`, and `ledger_verify_failures: 0`.
   - The history scrub JSON report shows `rows_with_plaintext_after: 0` for both `"Meta"."ObjValuesHistory"` and `omics_clinical.record_history`, and `ledger_verify_failures_all: 0` (`SELECT * FROM portal.fn_ledger_verify_all();` returns 0 rows).

### Sample Identifiers (`SampleCode`), Restricted Quasi-Identifiers, and Duplicate Consolidation (PR-C)

As part of the same HIPAA-aligned safeguards (`database/schema/37_omics_sample_code_and_restricted_fields.sql`):

- **Non-identifying `SampleCode`:** `portal."Samples"."SampleCode"` (`NOT NULL`, `UNIQUE`, default `omics_clinical.fn_generate_sample_code()` producing CSPRNG O22-compliant `SMP-<2 letters><6 base32>` codes) is exposed as `sample_code` (`Sensitivity = 'none'`) on `omics/Sample`, `omics/SequencingRun`, and `omics/AlignmentResult`, used as Meta `Label`, semantic list/filter identifier, workflow join key, and `portal.sp_list_group_sample_names` output.
- **Restricted `omics/Sample` fields (G1):** `sample_name` (may embed MRN/initials/partner identifiers), `age`, `height`, `weight` (quasi-identifiers), and `extras` (unstructured free-form JSONB that may carry notes or dates) are classified `Sensitivity = 'restricted'`. Trigger `trg_samples_forbid_plaintext_restricted` and `omics_clinical.fn_semantic_sample_create` fail closed (`GS400`) on any plaintext write into `portal."Samples"."SampleName"`, `"Age"`, `"Height"`, `"Weight"`, or `"Extras"`; all 5 columns are excluded from `omics_clinical.record_history`; `v_sample` and `fn_semantic_sample_list` return `NULL` for restricted columns; and authorized writes/reads go through `goliath_omics.security.sample_restricted` (`write_sample_restricted_fields` / `read_sample_meta_decrypted`). `bmi` and `stage` remain `Sensitivity = 'sensitive'` (read-audited clinical attributes for cohort stratification).
- **Duplicate `sample_name` consolidation:** `omics/SequencingRun.sample_name` and `omics/AlignmentResult.sample_name` (which duplicated `omics/Sample.sample_name`) are marked deprecated (`Required = false`, `Sensitivity = 'restricted'`). `sp_sequencing_run_record`, `sp_alignment_result_record`, and their semantic list functions stop writing/reading the duplicate and use `sample_code` + `sample_id` instead.
- **Idempotent Sample migration (dry-run default):** After configuring OpenBao Transit KEK and applying schema `37_*`, run:
  ```bash
  python3 scripts/migrate_sample_restricted_fields.py \
    --session-token-file /path/to/security-admin.token \
    --require-key-provider
  python3 scripts/migrate_sample_restricted_fields.py \
    --session-token-file /path/to/security-admin.token \
    --apply
  ```
  `--apply` encrypts existing `portal."Samples"` plaintext and any unencrypted live `"Meta"."ObjValues"` rows, `NULL`s the retired SQL columns, and consolidates duplicate `sample_name` values on `omics/SequencingRun` and `omics/AlignmentResult` into `sample_code` (clearing `sample_name` on those objects). Re-running is an idempotent no-op.
- **Future removal of deprecated duplicate `sample_name` fields (owner-approved only):** `37_omics_sample_code_and_restricted_fields.sql` intentionally does **not** drop the deprecated Meta fields or delete historical data. Once live migration is verified and the database owner gives explicit approval, `scripts/drop_deprecated_sample_name_duplicates.py` (dry-run default; `--apply` requires both `--owner-approved` and `--confirm-drop-deprecated-sample-name`, and fails closed if any non-null values remain) removes the deprecated `"Meta"."Fields"` entries on `omics/SequencingRun` and `omics/AlignmentResult` and refreshes their views.

### Raw Read File Client-Side Envelope Encryption & Storage Flow (PR-D)

As part of our HIPAA-aligned safeguards for raw sequencing read files (`.fastq`, `.fq`, `.fastq.gz`, `.fq.gz`, and `.bam`/`.cram` if stored):

- **Client-side streaming envelope encryption (`GLTHENC1`):** Before any raw read file leaves a worker for object storage (`workers/methyl_worker/sample_archive.py`), `methyl_domain.storage_encryption.encrypt_file_streaming` encrypts it in authenticated AES-256-GCM chunks (4 MiB default, O(chunk_size) memory for multi-GB FASTQs), binding `storage_endpoint_name`, `object_key`, `data_key_id`, `chunk_index`, and `is_final` in per-chunk AAD.
- **Per-object DEKs via GoliathApp G3 (no plaintext keys on disk):** Production workers use `LeaseBoundStorageKeySession` (`POST /v1/workers/storage/data-keys/issue` and `/release` backed by GoliathApp's configured `KeyProvider` / OpenBao Transit KEK; no new `platform/*` classes). DEKs are held only in mutable `bytearray` memory for the active task lease, never logged, and zeroed on exit. Production mode (`GOLIATH_ENV=production` or `GOLIATH_REAL_DATA_TARGET=1`) fails closed (`StorageKeyProviderRequiredError`) if no key provider is configured; a clearly labelled `LocalDevStorageKeySession` (ephemeral in-memory KEK) is permitted only in non-production.
- **Manifest & Meta `omics/StoredObject` provenance:** Each encrypted upload records a non-secret manifest (`format_version`, `alg`, `data_key_id`, `chunk_size`, `chunk_count`, `plaintext_size`, `ciphertext_size`, `plaintext_sha256`, `ciphertext_sha256`) in `storedObjects` and registers `data_key_id` + digests into Meta (`omics/StoredObject`, `AuditReads = true`) via `goliath_omics.security.storage_object_meta.register_encrypted_stored_object_meta` (`omics_clinical.sp_stored_object_register`), so access is RBAC-authorized and read-audited via `portal.sp_session_meta_obj_get`.
- **Scoped temp decryption & legacy backward compatibility:** Worker/alignment paths decrypt `GLTHENC1` objects via `workers/methyl_worker/fastq_source.decrypted_fastq_workspace` into a `0700` local temp directory (refusing shared `/work`) that is guaranteed to be cleaned up on exit or exception. Encrypted objects fail closed if no key session is configured. Already-stored legacy plaintext objects remain readable for backward compatibility and are explicitly flagged (`is_legacy_plaintext=True` + structured warning log without key/content) pending PR-F re-encryption. Storage-vendor policy hardening (e.g., QNAP S3 bucket policy / SSE / vendor keys) is handled separately in PR-E.
4. **Restore tenant/study data (W19 step 6):** Restore from PITR or decrypted logical dump into the disposable branch/scratch DB.
5. **Pre-opening shred replay and integrity verification (W19 step 7, schema owner):**
   - `SELECT portal.sp_replay_shred_ledger();` — re-destroys any `portal.data_key` rows present in `portal.shred_ledger` so subjects erased under O19 remain permanently unreadable (`[SHREDDED]`) even when a backup predates the erasure.
   - `SELECT * FROM portal.fn_ledger_verify_all();` — must return **0 rows** (covers `omics_clinical.record_history`, `omics_clinical.erasure_request_event`, `"Meta"."ObjValuesHistory"`, and all platform ledgers).
   - `SELECT portal.sp_security_meta_verify_production();` — confirms security Meta classes and ACL sync are intact.
   - Compare `portal.fn_ledger_checkpoint()` against the external anchor (`portal.sp_session_ledger_anchor_compare`).
6. **Record the drill (`platform/RestoreDrill`):** Call `portal.sp_session_restore_drill_record(...)` (or run `python3 scripts/omics_restore_drill_verify.py` with `GOLIATH_RESTORE_DRILL_SESSION_TOKEN` set) to persist RTO, RPO, `ShredKeysReplayed`, `LedgerVerifyOk`, and `SecurityMetaVerifyOk` into `platform/RestoreDrill`.

---

## Separate Identity Vault Database (HIPAA O18, Option 3 only)

When a partner selects **Option 3** (Goliath-held identity vault + de-identified external storage), subject identities and original-filename mappings live in a **dedicated, separate PostgreSQL Identity Vault database** — **never** co-located in the results-tier database (`GoliathOmics_v2`) and **never** applied to production or the legacy read-only `GoliathOmics` database without explicit approval and a Neon backup branch.

- **Strict schema separation:** `database/vault_schema/` is intentionally excluded from `scripts/domain_schema_order.sh` and `workflow_engine/sql_pg/apply_schema.sh`. Both `scripts/apply_identity_vault_schema.sh` and `database/vault_schema/01_omics_identity_vault.sql` fail closed if the target database contains `omics_clinical` or targets a protected/results-tier database name.
- **BAA-covered infrastructure & backups (OD4/OD5):** Both the Identity Vault PostgreSQL database and all of its backups, PITR snapshots, and Neon restore branches **must** remain exclusively on BAA-covered infrastructure (for example Neon Scale with a signed BAA or PostgreSQL on a BAA-covered host). Never export or copy vault backups to non-BAA storage.
- **Separate encryption keys / OpenBao Transit mount (G1/G8):** Configure a dedicated OpenBao Transit mount and KEK for the Identity Vault database, isolated from the results-tier KEK. All direct-identifier fields on `omics/VaultSubject` (`full_name`, `date_of_birth`, `mrn`, `email`, `phone`, `external_identifier`) and `omics/FileNameLink.original_filename` are marked `"Meta"."Fields"."Sensitivity" = 'restricted'` so `"Meta"."ObjValues"` and `"Meta"."ObjValuesHistory"` store AES-256-GCM ciphertext envelopes only.

### Official Identity Vault apply and restore order

1. **Apply GoliathApp platform schema** (same pinned SHA as the release) to the dedicated vault database over verified TLS (`PGSSLMODE=verify-full`, `PGSSLROOTCERT`):
   ```bash
   export PGHOST=... PGPORT=5432 PGDATABASE=goliath_omics_vault PGUSER=... PGPASSWORD=...
   export PGSSLMODE=verify-full
   bash scripts/apply_goliathapp_schema.sh --release-dir /path/to/unpacked/release
   ```
2. **Apply Omics Identity Vault schema** (never `apply_domain_schema.sh` / `apply_omics_schema.sh`):
   ```bash
   bash scripts/apply_identity_vault_schema.sh
   ```
3. **Configure least-privilege runtime roles** (`scripts/apply_gateway_db_roles.sh`) and register the vault database as a separate product database on the platform host.
4. **Restore & shred replay:** After any vault backup restore onto a **disposable BAA-covered branch/scratch database** (never over live production or `GoliathOmics`), run `SELECT portal.sp_replay_shred_ledger();` and verify `SELECT * FROM portal.fn_ledger_verify_all();` returns **0 rows** (covering `omics_vault.reidentification_audit_ledger`, `portal.shred_ledger`, and `"Meta"."ObjValuesHistory"`).

---

## Cross-links

- **GoliathApp (platform) docs (published):** [GoliathApp documentation](https://goliath-research.github.io/GoliathApp/) — use for platform adoption and portal shell; detailed “populate platform database” guidance may live in GoliathApp’s repo/docs separately from Omics.
- **Security:** [GoliathApp inheritance](../security/goliathapp-inheritance.md) (which of these modules apply to Omics automatically and which need Omics work) and [HIPAA implementation status](../security/hipaa-status.md).
- **Omics:** [Semantic layer integration](semantic-layer.md), [Dependency direction](dependencies.md), [Release, deploy, and worker enrollment](../operators/release.md), [Deploy targets](../deploy-targets.md), [Start a SamplePrep instance](../operators/start-sample-prep.md).

---

## Local validation (docs / CI)

Documentation builds are validated with `mkdocs build` (see [`mkdocs.yml`](../../mkdocs.yml)). The SQL snippets in this guide are **illustrative**; use your real release paths and secrets. For ledger queries, use [`docs/examples/sql/verify_schema_ledgers.sql`](../../docs/examples/sql/verify_schema_ledgers.sql).

**Disposable Postgres smoke (two consecutive full passes):** [`docs/examples/bin/smoke_populate_disposable_db.sh`](../examples/bin/smoke_populate_disposable_db.sh) starts Postgres on **127.0.0.1** and an ephemeral TCP port (`rest.connection.build_postgres_conninfo` uses a URI; Unix socket paths in `PGHOST` break parsing), applies both schema bundles, runs cfg sync (`cfg.cfg_repo_*`) → `seed_action_catalog.py` → `deploy_workflow_definitions.sh` (set **`GOLIATH_APP_ROOT`** so `goliath_app` imports during compile; the script exports **`PYTHONPATH`** with App root + `workflow_engine` + Omics `workers`), inserts a minimal `cfg.study`, enqueues `cfg.study_start_request`, and runs [`verify_population_invariants.sql`](../examples/sql/verify_population_invariants.sql). Requires PostgreSQL client **and** server binaries (`initdb` / `pg_ctl` / `psql`), `jq`, and checkouts for **`GOLIATH_APP_SQL_DIR`** / **`GOLIATH_APP_ROOT`** (same pin as your release). It does **not** start the gateway or workers. Pip may warn about missing optional **`goliath-gateway`** transitive deps when installing `domain` with `--no-deps`; that does not affect this smoke path.

Evidence (Nov 2026 run on PR branch):

```text
NOTICE:  Queued cfg.study_start_request id=1 status=queued workflow_version_id=1
...
OK smoke pass 1
OK smoke pass 2
OK: smoke_populate_disposable_db (two full passes; no gateway/workers)
```

Ledger rows matched bundle SHAs from that run (`wf.schema_release.goliathapp_sha` / `wf.omics_schema_release.omics_sha` printed by [`verify_schema_ledgers.sql`](../examples/sql/verify_schema_ledgers.sql)).
