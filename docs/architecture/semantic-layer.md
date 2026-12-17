# Semantic layer integration

GoliathOmics is a descendant application on [GoliathApp](https://github.com/Goliath-Research/GoliathApp). The platform owns the portal shell, organization tenancy, semantic registry machinery, gateway, and least-privilege database roles. This repository owns genomics domain tables, clinical portal APIs, the typed **ActionSpec** catalog, worker handlers, and the release scripts that apply both layers in order.

Platform background: [GoliathApp semantic layer](https://goliath-research.github.io/GoliathApp/semantic-layer/) and [semantic extensions](https://goliath-research.github.io/GoliathApp/semantic-extensions/). Dependency direction: [dependencies.md](dependencies.md).

## Ownership at a glance

| Concern | Owner | Where it lives |
|---------|--------|----------------|
| Portal UI and shell (`NavTree`, `Organizations`, RBAC scope columns, semantic registry DDL) | GoliathApp | GoliathApp repository and release `goliathapp-sql/sql_pg/` |
| Organization tenancy (`portal."Organizations"`, `Customers.OrganizationID`) | GoliathApp shell + Omics clinical DDL | GoliathApp P1a; Omics `portal_clinical_schema.sql` |
| Clinical / customer tables (`Customers`, `Diseases`, `Samples`, …) | GoliathOmics | `database/schema/01_portal_clinical_*.sql` (legacy `workflow_engine/sql_pg/` symlinks) |
| Typed action catalog (`ActionSpec`, `wf.workflow_action`, JSON schemas) | GoliathApp machinery + Omics specs | `goliath_app.actions`; Omics entry point `goliath.action_catalogs` / `omics` |
| Worker dispatch metadata (CLI, capabilities, affinity) | GoliathOmics | `workers/methyl_worker/action_runtime.py` |
| Gateway worker REST (enroll, session, claim, submit) | GoliathApp | `methyl-gateway` wheel |
| DB roles `goliath_gateway`, `goliath_portal` | GoliathApp | `database_gateway_roles.sql` in the GoliathApp bundle |

```mermaid
flowchart TB
  subgraph platform["GoliathApp apply (per release)"]
    GA["goliathapp-sql / apply_schema.sh"]
    ROLES["database_gateway_roles.sql\n(roles + grants)"]
  end

  subgraph omics["GoliathOmics apply (per release)"]
    OM["omics-sql / apply_omics_schema.sh"]
    CUT["migrations/20261023_semantic_p1b_organization_cutover.sql\n(upgrade only, once)"]
  end

  subgraph deploy["deploy_target.sh schema + catalog sync"]
    PWD["apply_gateway_db_roles.sh\n(role passwords)"]
    SEED["seed_action_catalog.py --use-db"]
    CFG["sync_cfg_profiles_and_action_catalog.py --skip-seed"]
  end

  GA --> OM
  CUT -.->|"before first P1b apply on legacy DB"| GA
  GA --> ROLES
  OM --> PWD
  PWD --> SEED
  SEED --> CFG
```

## Platform bundle (`goliathapp-sql`)

Each release records a GoliathApp commit in `manifest.json` → `goliathapp_sql` and ships the ordered `workflow_engine/sql_pg` scripts in `goliathapp-sql/` (see [Deploy targets](../deploy-targets.md#goliathapp-schema-once-per-release)). As of the R1 platform pin (**GoliathApp `1a0fe269`**, Nov 2026), that bundle includes the Meta redesign DDL (`meta_schema.sql`, `meta_model_phase_*`, `meta_model_semantic.sql`, `meta_api_parity.sql`), shared inventory (`inv_schema.sql`, `inv_api.sql`, `inv_semantic.sql`), portal shell and semantic registry scripts, `wf` engine DDL, RBAC/session APIs, and cfg/process-pack DDL. Omics does not fork that list: `scripts/bundle_goliathapp_sql.py` copies GoliathApp’s `apply_schema.sh` order verbatim. Greenfield and per-release upgrades apply the **full** bundle once per release via `scripts/apply_goliathapp_schema.sh`; existing production databases that predated Meta or `inv` must already be on a GoliathApp baseline that includes those scripts before the first post-R1 release apply (coordinate apply order with platform DBAs—there is no separate Omics-owned migration for platform DDL).

## Organization tenancy (P1b)

Every `portal."Customers"` row carries a non-null **`OrganizationID`** foreign key to `portal."Organizations"`. Clinical list APIs and cross-schema joins scope data through that column (see `portal_clinical_api.sql`). Contract rows use **`OrganizationID`** instead of legacy `CustomerID` after cutover.

**Greenfield installs** (new database): run GoliathApp `apply_schema.sh`, then `scripts/apply_domain_schema.sh` (or legacy `workflow_engine/sql_pg/apply_schema.sh`, or release `apply_omics_schema.sh`). No cutover script is required.

**Upgraded databases** (pre–P1a EpiPortal or early pilots): run the one-time migration **before** the first P1b release apply:

```bash
psql -v ON_ERROR_STOP=1 -f workflow_engine/sql_pg/migrations/20261023_semantic_p1b_organization_cutover.sql
```

That script backfills `OrganizationID` on `Customers`, rewrites `Contract."Contracts"` from `CustomerID` to `OrganizationID`, and migrates RBAC scopes from institution/lab keys to organization scope. It is **not** in `apply_schema.sh` or the release `omics-sql` bundle.

## Portal shell vs clinical domain

GoliathApp P1a owns the **portal shell**: navigation tree, organizations, session entry points, and semantic registry tables (`portal.semantic_*`). GoliathOmics P1b owns **clinical domain** DDL and APIs:

- `database/schema/01_portal_clinical_schema.sql` — customer, disease, sample, and related tables (with `Customers.OrganizationID`)
- `database/schema/02_portal_sample_extras_schema.sql`, `03_legacy_cross_schema_fks.sql`
- `database/schema/04_portal_clinical_api.sql`, `05_portal_clinical_api_parity.sql`, `06_portal_clinical_nav.sql`
- `database/schema/08_omics_semantic_mvp.sql`, `09_portal_semantic_row_types.sql` — read-only `omics_clinical.fn_semantic_*` list functions and composite row types for Exograph (R3)

Apply order is fixed in `scripts/domain_schema_order.sh` (`scripts/apply_domain_schema.sh`). Release bundles still list legacy `sql_pg/` names via symlinks; `scripts/bundle_omics_sql.py` reads `workflow_engine/sql_pg/apply_schema.sh`, which delegates to the same order.

## Omics semantic catalog (R3, read-only MVP)

Clinical portal reads can register as **semantic entities** and **requests** in namespace `omics` (Crop/Factory pattern). Python specs live in `src/goliath_omics/semantic/`; export produces `schemas/semantic/catalog.json` and `database/schema/09_portal_semantic_row_types.sql`. After domain SQL apply, seed the platform registry:

```bash
pip install -e domain
goliath-omics-seed-semantic   # portal.sp_semantic_register_* from SEMANTIC_CATALOG
goliath-omics-seed-nav        # NavTree nodes + frame keys for list frames
```

List functions require **`p_user_id`** and scope through GoliathApp RBAC helpers (`portal.fn_semantic_user_organization_ids`). Legacy `portal.sp_list_*` procs remain for backward compatibility; portal frames call semantic requests via the gateway/Exograph path.

CI drift check: `goliath-omics-semantic-export --check schemas/semantic/catalog.json --row-types database/schema/09_portal_semantic_row_types.sql`.

## Clinical classes and semantic entities

Clinical entities are stored in Meta on the canonical **`omics/*`** classes (`omics/Customer`, `omics/Disease`, `omics/Institution`, `omics/Patient`, `omics/Sample`, `omics/LabBatch`) under GoliathApp `platform/*` parents. Legacy `Omics*` subclasses have been folded into those classes and removed. Generated `VOmics*` views remain as stable `TableName` aliases. Fields and semantic registry links are applied via `goliath-omics-seed-meta-classes`.

The table below records the classes, the older portal table names used during the cutover, and the write requests still in use:

| Entity | Meta class | Legacy table | Semantic write requests (PR2) | Cutover flags (`omics_clinical.meta_cutover_flag`) |
|--------|------------|--------------|--------------------------------|-----------------------------------------------------|
| Customer | `omics/Customer` | `portal."Customers"` | `omics.customer.create` | `dual_write_legacy_meta`, `read_from_meta` |
| Disease | `omics/Disease` | `portal."Diseases"` | `omics.disease.create`, `omics.disease.update` | same |
| Patient | `omics/Patient` | `portal."Patients"` | `omics.patient.create`, `omics.patient.update` | same |
| Sample | `omics/Sample` | `portal."Samples"` | `omics.sample.create`, `omics.group.add_sample` | same |
| Lab batch | `omics/LabBatch` | `portal."Batches"` | (mirror/backfill) | same |
| Institution | `omics/Institution` | `portal."Institutions"` | `omics.institution.create`, `omics.institution.update` | same |

**`omics/Institution`** is a Meta-stored clinical entity under `platform/Organization`, the same parent as `omics/Lab`. `portal."Institutions"` is a named clinical or research organization (hospital, university, clinic) that patients belong to; it is linked many-to-many to customers and labs, so it is not a child of `omics/Customer`. It is not `platform/Site` (an operational configuration document). Its fields are only those on `portal."Institutions"`: `legacy_institution_id` (import key from `ID`) and `name` (from `Name`). `Patient.institution_id` is a typed relation to this class. Existing portal rows are kept; `omics_clinical.sp_meta_backfill_entity('institution')` projects them into Meta without deletes. Public ENA/SRA runs already recorded in this database can be turned into `omics/Institution` (name `ENA`), `omics/Patient` (donor id as `external_id`), and `omics/Sample` rows with [`scripts/import_ena_public_samples.py`](../../scripts/import_ena_public_samples.py); see [Import public ENA/SRA samples](../operators/ena-public-samples.md). Official patient writes are `omics.patient.create` / `omics.patient.update`.

**Entities stored outside Meta** still map to one owning Meta class through `owner_class_name` (GoliathApp `SemanticEntitySpec`): `omics.group` → `omics/Group` (under `platform/Entity`), `omics.lab` → `omics/Lab` (under `platform/Organization`), `omics.lab_reagent` → `platform/Lot`. Their rows stay in `omics_clinical` / `omics_lab_inv` views. `goliath-omics-seed-semantic` sets `meta_class_id` from that class and, in the same transaction, calls GoliathApp `"Meta".sp_grant_semantic_entity_class_read('omics')` so every role that runs these requests today keeps class read; the seed fails if `portal.fn_semantic_entity_class_read_gaps('omics')` is not empty.

**Clinical entities: one class per concept.** `omics.disease`, `customer`, `institution`, `patient`, `sample` and `lab_batch` are stored in Meta on `omics/Disease`, `omics/Customer`, `omics/Institution`, `omics/Patient`, `omics/Sample` and `omics/LabBatch`, which own all 27 clinical fields. `database/schema/19_omics_meta_legacy_class_fold.sql` folds the old `OmicsDisease`, `OmicsCustomer`, `OmicsPatient`, `OmicsSample` and `OmicsLabBatch` subclasses into them: it aborts unless each one is empty and unreferenced, then drops its `VOmics*Legacy` view, its own `meta/class/Omics*` types and the class. Each semantic attribute reads the field of the same name on the entity's class; `legacy_*_id` fields stay optional import keys (the `*_id` key attributes). Reference fields are typed as relations: their type (`omics/ref/<target>`) derives from the previous integer type and carries `x-goliath-relation` with the target entity, class and key:

| Field | Relation |
|---|---|
| `omics/Sample.patient_id` | `omics.patient` (`omics/Patient`) |
| `omics/Sample.customer_id` | `omics.customer` (`omics/Customer`) |
| `omics/Sample.disease_id` | `omics.disease` (`omics/Disease`) |
| `omics/Disease.parent_id` | `omics.disease` (`omics/Disease`) |
| `omics/LabBatch.lab_id` | `omics.lab` (`omics/Lab`) |
| `omics/Customer.organization_id` | `core.organization` |
| `omics/Patient.institution_id` | `omics.institution` (`omics/Institution`) |

`scripts/verify_omics_semantic_fields.sh` lists every omics attribute with its owning class and field (`omics_clinical.fn_semantic_attribute_fields()`) and fails if a Meta-stored entity reads a column that is not a field of its class, if one of the 27 fields leaves its class, or if a reference field is not a relation.

**Apply (release):** `10_omics_meta_clinical_classes.sql`, `11_omics_meta_semantic_writes.sql`, `12_omics_meta_backfill_api.sql` via `scripts/apply_domain_schema.sh`.

**Seed (once per environment after apply):**

```bash
goliath-omics-seed-meta-classes
goliath-omics-seed-semantic
# After GoliathApp seed_action_catalog.py --use-db (requires Meta.sp_meta_upsert_action_method):
goliath-omics-seed-meta-action-methods
```

**Action ownership.** Every action is a method on exactly one owning class. `goliath-omics-seed-meta-action-methods` binds omics actions to `omics/*` classes, mapped through the entity: `sample` maps to `omics/Sample`, and the `pipeline`, `validation` and `context` actions map to `omics/Study`, which is the class of the `omics.study` semantic entity. It skips any action that a `platform/*` class already owns. It then calls GoliathApp's `"Meta".sp_derive_action_methods('omics')`. That step derives each method's typed parameters from the action's input schema and binds the action to its semantic entity. The seed prints any action that still needs attention.

`--remove-platform-duplicates N` deletes the `omics/*` copies of platform-owned action methods, after a Neon backup. It deletes nothing unless it finds exactly `N` of them. On GoliathOmics_v2 it removed 12 copies on 2026-11-19: 8 `workflow.*`, `validation.plan_iterations` and 3 `inv.stock.*`.

**Pipeline profile and site parameter documents.** `goliath-omics-seed-config-document-types` registers `omics/PipelineProfile` (from `schemas/config/profile.schema.json`) for cfg kind `pipeline_profile` and `omics/SiteParameters` (from `schemas/config/site_manifest.schema.json`) for cfg kind `site`. Both are self-contained schema bundles. GoliathApp's generic typed grid edits them; there is no child-app UI. See [Site parameters](site-parameters.md) for fields, defaults, and precedence.

**GoliathOmics_v2 full portal host path (fresh DB, idempotent):**

```bash
# GoliathApp checkout: workflow_engine/sql_pg/
bash workflow_engine/sql_pg/apply_schema.sh
psql -v ON_ERROR_STOP=1 -f workflow_engine/sql_pg/seed_platform_nav_tree.sql
# Omics repo root:
bash scripts/apply_domain_schema.sh
pip install -e domain
goliath-omics-seed-meta-classes
goliath-omics-seed-semantic
python workflow_engine/sql_pg/seed_action_catalog.py --use-db
goliath-omics-seed-meta-action-methods
goliath-omics-seed-config-document-types
bash scripts/sync_cfg_profiles_and_action_catalog.py   # when cfg JSON ships with release
bash scripts/deploy_workflow_definitions.sh
bash scripts/deploy_mc_workflow_definitions.sh         # also upserts cfg.domain_program rows
```

**Production backfill (one entity at a time, after Neon backup):**

```bash
export PGHOST=... PGDATABASE=... PGUSER=...   # use deploy profile / Neon direct host
# PGPASSWORD from secret store — do not log
./scripts/omics_meta_backfill_verify.sh disease
./scripts/omics_meta_backfill.sh disease --enable-dual-write
./scripts/omics_meta_backfill_verify.sh disease
```

Rollback per entity: `./scripts/omics_meta_backfill_rollback.sh disease` (clears Meta mirrors only; legacy rows untouched).

## Typed ActionSpec catalog (O1)

Workflow actions are **data**: each action has a stable name, capability, JSON input/output schemas, and optional in-process handler path. GoliathApp provides `ActionSpec`, the merged catalog loader (`goliath_app.actions.registry.load_action_catalog`), and engine actions in the `engine` namespace. GoliathOmics registers domain actions through setuptools entry points:

```toml
[project.entry-points."goliath.action_catalogs"]
omics = "goliath_omics.actions.catalog:ACTION_CATALOG"
```

The `goliath-omics` package (`domain/pyproject.toml`, sources in `src/goliath_omics/`) registers the entry point. R2 re-exports the built catalog from `workers/methyl_worker/action_catalog.py`; `action_runtime.py` holds **runtime dispatch** rows (CLI tools, affinity, idempotency) used by workers and by `wf.workflow_action` CLI metadata.

After schema apply, **`workflow_engine/sql_pg/seed_action_catalog.py --use-db`** upserts:

1. **Semantic rows** — every merged `ActionSpec` into `wf.workflow_action` / `wf.workflow_action_schema` via `wf_repo_upsert_semantic_action` and `wf_repo_upsert_action_schema`
2. **Runtime metadata** — omics `RUNTIME_CATALOG` dispatch fields via `wf_repo_upsert_workflow_action`

Release deploy runs this automatically inside `scripts/deploy_target.sh` → `run_catalog_sync` **before** `deploy_workflow_definitions.sh`, so compiled DomainPrograms resolve action names that already exist in the database. Manual equivalent:

```bash
export PGHOST=... PGDATABASE=... PGUSER=... PGPASSWORD=...
# Install methyl-gateway wheel or editable goliath_app + workers on PYTHONPATH
python workflow_engine/sql_pg/seed_action_catalog.py --use-db
```

CI checks exported JSON drift with `goliath-export-action-schemas` against `schemas/actions/catalog.json`.

### Core override: `validation.plan_iterations`

Monte Carlo study planning is a **core** action in GoliathApp (`namespace=core`). GoliathOmics supplies a typed **override** (`overrides="core"`, `namespace=omics`) in `workers/methyl_worker/omics_core.py`: subclasses of `PlanIterationsInput` / `PlanIterationsOutput` add omics-only fields (worker tool names, ordered comparison labels, centroid seed groups) while keeping the same `action_name` **`validation.plan_iterations`**. The portal may still pre-plan via `POST /v1/validation/plan-iterations`; workflow nodes use the merged catalog row the seeder wrote.

Platform `workflow.*` compute actions (for example `workflow.compute`) live in **`goliath_app.engine`** only; they are not registered from this repository.

## Worker session auth (O2)

Worker **enrollment** is unchanged: `POST /v1/workers/enroll` with `cluster_key`, `external_worker_key`, and capabilities. The gateway returns numeric **`worker_id`** and enrollment **`worker_token`** (identity), stored in `/etc/methyl/worker-token`.

Before claiming tasks, the poll loop opens a **gateway session**:

| Step | HTTP | Headers / body |
|------|------|----------------|
| Open session | `POST /v1/workers/session` | Body: `worker_id`. **No** `Authorization` on this call. Identity: `X-Goliath-Worker-Token: <enrollment token>`. |
| Claim / submit | `POST /v1/workers/tasks/request`, `POST /v1/workers/tasks/{id}/submit` | `Authorization: Bearer <session token>`, `X-Goliath-Worker-Token`, `worker_id` in JSON body |
| Heartbeat | Same session routes | Bearer + identity header; runner refreshes the session before TTL (`WORKER_HEARTBEAT_SECONDS` × `WORKER_SESSION_MISS_FACTOR`) |

Implementation: `workers/methyl_worker/client.py`, `workers/methyl_worker/runner.py`. Session DDL and `wf` worker session procedures ship in the **GoliathApp** bundle (`rbac_session_tokens.sql`, `wf_worker_session_api.sql`); Omics documents policy only in `workflow_engine/sql_pg/migrations/20261023_semantic_o2_worker_session_auth.sql`.

Operators: [Deployment and distributed workflow](../usage/14-deployment-and-distributed-workflow.md#worker-configuration) and [Release, deploy, and worker enrollment](../operators/release.md#worker-enrollment).

## Database roles: `goliath_portal` and `goliath_gateway`

GoliathApp **`database_gateway_roles.sql`** creates two login roles:

- **`goliath_gateway`** — used by `methyl-gateway` when a gateway role password is configured
- **`goliath_portal`** — used by application backends that call `portal.sp_*` only (no direct table `SELECT`)

Grants are least-privilege: execute on approved procedures, not broad DML on `wf` / `portal` tables.

After GoliathApp and Omics SQL apply, **`scripts/apply_gateway_db_roles.sh`** sets login passwords from the environment. Deploy resolves profile secrets `GOLIATH_GATEWAY_DB_PASSWORD` and `GOLIATH_PORTAL_DB_PASSWORD` (see `deploy/targets/goliath-test.json` and [Deploy targets](../deploy-targets.md#goliath-test)). Schema apply continues to use the admin `database.user`; role passwords are applied in the same `run_schema` transaction batch.

Workers **do not** receive database connection strings; they talk to the gateway over HTTPS only.

## Semantic UI Phase 4: Child-App Adoption (GoliathApp `9db13b3e`)

GoliathOmics adopts GoliathApp Semantic UI Phases 1–3 and the generic entity UI resilience fixes (`9db13b3e96e980c810f1a99ef91fc7a3d6559f81`) purely through PostgreSQL metadata, Python specs, and generated Exograph files — with zero omics-specific code in GoliathApp:

1. **Entities, attributes & HIPAA G1 sensitivity (`src/goliath_omics/semantic/catalog.py`):**
   Registers all 12 `omics.*` entities — including `omics.study`, `omics.lab_batch`, `omics.sequencing_run`, and `omics.alignment_result` — along with list and typed write requests (`omics.study.list`, `omics.study.request_start`, `omics.lab_batch.list`, `omics.sequencing_run.list`, `omics.alignment_result.list`). All 13 `*ListParams` models declare `limit: Optional[int]` (`1..500`) alongside GoliathApp's reserved `limit` validation. PHI/identifier attributes carry explicit `sensitivity`: `omics.patient.external_id` and `omics.patient.year_born` are `'restricted'` (HIPAA O10/O11 G1); `patient.{name,sex,race,ethnicity}`, `sample.{sample_name,age,bmi,stage}`, `sequencing_run.sample_name`, and `alignment_result.sample_name` are `'sensitive'` (O24); `alignment_result.{bam_path,output_dir,qc_metrics_path}` are `'internal'`.
2. **Legacy-keyed Meta object key convention (`meta_object_id`, `role = 'meta_key'`):**
   `database/schema/35_omics_semantic_meta_key.sql` and `src/goliath_omics/semantic/catalog.py` expose `meta_object_id` (`"MetaObjectID"`, `NULL` when unmapped) from `omics_clinical.fn_semantic_{customer,disease,patient,sample,lab_batch,institution}_list` and register `meta_object_id` in `portal.semantic_attribute` with `role = 'meta_key'`. GoliathApp's `/app/entities/omics/*` UI and `PATCH` handler resolve the real `"Meta"."Objs"."ID"` from `meta_object_id` before calling `portal.sp_session_meta_obj_update`. Legacy rows whose `meta_object_id` is `NULL` remain read-only in the UI until they are mirrored into scoped Meta objects — either via `./scripts/omics_meta_backfill.sh <entity> --enable-dual-write` or by creating/entering records through the UI. Direct Meta-backed entities (`study`, `sequencing_run`, `alignment_result`) already return `v."ID"` as their key.
3. **Relation graph (`Meta.MetaLinks` + `portal.semantic_relation`) & Meta-ID relation convention:**
   `database/schema/34_omics_semantic_ui_phase4.sql` and `goliath-omics-seed-semantic` seed bidirectional `MetaLinks` and `portal.semantic_relation` rows across `Customer -> Study -> Patient/Sample -> LabBatch -> SequencingRun -> AlignmentResult` (plus `Institution`, `Disease`, and `Lab`) with cardinality, hierarchy, join attributes, navigation roles, and allowed workflow transitions.
   - **Meta-ID relation attributes and filters:** Every relation attribute and filter parameter exposed by `omics.*.list` whose target entity is Meta-backed carries and filters by the target record's **Meta object ID (`"Meta"."Objs"."ID"`)** rather than legacy/internal keys — resolved via `omics_clinical.study_meta_link` (`study_id`), `omics_clinical.wf_meta_object_link` (`sequencing_run_id`), and `portal.*."MetaObjectID"` (`sample_id`, `lab_batch_id`, `customer_id`, `patient_id`, `disease_id`, `parent_id`, `institution_id`) using the `omics_clinical.fn_resolve_*_meta_id` helpers. Unresolvable or unmirrored relations return `NULL` rather than falling back to legacy/internal IDs. `portal.semantic_relation` join attributes (`source_attribute_code` / `target_attribute_code`) match these Meta IDs (`study_id`, `sequencing_run_id`, and `meta_object_id` on legacy-keyed entities), while non-Meta targets (`omics.lab.lab_id`, `core.organization.organization_id`) keep their native keys.
4. **Dynamic `/app/entities` navigation & typed actions (`portal.semantic_nav_binding`, `portal.semantic_action_binding`):**
   `database/schema/16_omics_portal_host_nav.sql` replaces the legacy hand-written `/app/omics/*` nav with dynamic `/app/entities/omics/<entity_code>` nodes bound in `portal.semantic_nav_binding`. `34_omics_semantic_ui_phase4.sql` registers `study.request_start` as a typed `wf.workflow_action` + `omics/Study.request_study_start` Meta method + `portal.semantic_action_binding` wrapping `portal.sp_request_study_start` with zero raw JSON inputs.
5. **Auto-generated branching guided workflows & SSE entity dashboards:**
   `portal.sp_session_generate_guided_workflow` / `sp_session_start_guided_workflow` synthesize a branching guided flow (`IF`/`SWITCH`/`FOREACH`/`WAIT_EVENT`) directly from `omics.study` relations and `study.request_start` while stripping all G1 `'restricted'` fields. `34_omics_semantic_ui_phase4.sql` binds four `platform/EntityDashboardTemplate` objects (`omics_study_operations`, `omics_lab_batch_operations`, `omics_sequencing_run_operations`, `omics_alignment_result_operations`) with `RefreshMode = 'sse'` for real-time run/analysis monitoring.
6. **Seeded operator saved views & dashboards (`platform/OperatorView`, `platform/Dashboard`):**
   `goliath_omics.seed.views_dashboards` (invoked automatically by `python3 -m goliath_omics.seed.semantic_catalog`, or standalone via `python3 -m goliath_omics.seed.views_dashboards` / `goliath-omics-seed-views`) idempotently populates seven scope-visible omics saved views over existing declared `omics.*.list` requests (**Studies**, **Runs per study**, **Sequencing runs by study**, **Alignment results by run**, **Samples**, **Lab batches**, **Customers**) and the **Omics operations** 4-panel dashboard (**Studies by state**, **Runs per study**, **Recent sequencing runs**, **Recent alignment results by engine**) in `portal.operator_view`, `portal.operator_dashboard`, and `portal.operator_dashboard_widget`, syncing their backing `platform/OperatorView` and `platform/Dashboard` Meta objects via `portal.fn_operator_view_sync_meta` and `portal.fn_operator_dashboard_sync_meta`. All views omit `'sensitive'`, `'restricted'`, and `'internal'` attributes (such as `sample_name` and alignment storage paths), use only declared filter parameters with bounded `limit` (`1..500`), and seed only for existing active organization scopes in `"RBAC"."Scopes"` without inventing tenants or users.
7. **Merged Exograph façade (`exo/`):**
   `exo/src/index.exo` and `exo/src/semantic.ts` are generated from the merged GoliathApp + GoliathOmics catalogs and checked for drift in CI:

```bash
goliath-omics-semantic-export \
  --catalog schemas/semantic/catalog.json \
  -o database/schema/09_portal_semantic_row_types.sql

goliath-exograph-gen \
  --catalog /path/to/GoliathApp/schemas/semantic/catalog.json \
  --catalog schemas/semantic/catalog.json \
  --out exo

goliath-exograph-gen \
  --catalog /path/to/GoliathApp/schemas/semantic/catalog.json \
  --catalog schemas/semantic/catalog.json \
  --out exo --check
```

## Operator checklist

### New environment

1. Apply GoliathApp SQL from the release bundle (`apply_goliathapp_schema.sh`).
2. Run GoliathApp `seed_platform_nav_tree.sql` (for shared platform host deployments).
3. Apply Omics domain SQL (`apply_omics_schema.sh` or `scripts/apply_domain_schema.sh`, files `01_*`–`35_*`).
4. Set `GOLIATH_GATEWAY_DB_PASSWORD` / `GOLIATH_PORTAL_DB_PASSWORD` and run `apply_gateway_db_roles.sh` (or full `deploy_target.sh --component schema`).
5. Run catalog sync (deploy) or manually: `seed_action_catalog.py --use-db`, then `deploy_workflow_definitions.sh`, then cfg sync if needed.
6. Populate Semantic UI metadata (no patient/customer rows): `goliath-omics-seed-meta-classes`, `goliath-omics-seed-semantic` (registers entities, sensitivity, relations, requests, nav & action bindings, plus scope-visible omics saved views and the **Omics operations** dashboard for existing active organization scopes), and `goliath-omics-seed-meta-action-methods`.
7. Enroll workers; poll path opens gateway sessions automatically.

### Legacy database first P1b upgrade

1. Run `migrations/20261023_semantic_p1b_organization_cutover.sql` once.
2. Continue with the normal per-release GoliathApp + Omics apply and catalog sync.

## Related

- [Release, deploy, and worker enrollment](../operators/release.md)
- [Deploy targets](../deploy-targets.md)
- [Config registry](../usage/19-config-registry.md) — cfg sync and `sync_cfg_profiles_and_action_catalog.py`
- [Content-addressed action store](../usage/17-content-addressed-action-store.md) — execution-scope hooks from the omics entry point
