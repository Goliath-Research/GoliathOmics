# Operator Guide: Semantic Entity Pages, Views, and Dashboards

This guide covers the **GoliathOmics** operator portal at <https://omics.goliathresearch.com> for the `omics` semantic namespace (`study`, `sequencing_run`, `alignment_result`, `sample`, `lab_batch`, `customer`, and related entities). Production runs GoliathApp `207cc58`, which serves semantic entity pages, saved views, dashboards, and tree editors.

For generic platform behavior, see GoliathApp's own documentation rather than duplicating it here:

- [GoliathApp Operator Portal Guide](https://github.com/Goliath-Research/GoliathApp/blob/main/docs/operator-portal-guide.md)
- [GoliathApp Semantic Extensions](https://github.com/Goliath-Research/GoliathApp/blob/main/docs/semantic-extensions.md)

All screenshots below were captured from production (scope 1) on `2026-12-15` (UTC-5 local time; all portal data timestamps are UTC) signed in as David Izada Rodriguez with role `god_architect`.

---

## 1. Who this is for and how to sign in

This guide is for GoliathOmics operators, bioinformatics leads, and organization administrators who inspect studies, sequencing runs, and alignment results, edit metadata, manage saved views and dashboards, or trigger workflow actions in the portal.

- Open <https://omics.goliathresearch.com> and sign in with **Microsoft / Entra** operator sign-in.
- **Never use a dev login in production.**
- Once signed in, the top bar displays your name, email, active role (for example `god_architect` or `organization_admin`), and controls to **Switch role** or **Sign out**.

---

## 2. Navigating the portal

The left navigation rail organizes platform administration, Meta model inspection, workflow monitoring, semantic metadata, saved views, and domain entities.

![Left navigation showing Semantic layer, Views & dashboards, and Entities groups](images/operator-guide/01-nav.png)

Key navigation groups for omics operators:

- **Semantic layer**: `Namespaces`, `Entities`, `Attributes`, `Requests` — inspect the registered semantic catalog metadata.
- **Views & dashboards**: `Views`, `Dashboards` — saved views and custom dashboards in the active scope.
- **Entities**: `Customers`, `Institutions`, `Patients`, `Diseases`, `Samples`, `Sample groups`, and other `omics` entities through `Alignment results`.

### Route patterns

| Purpose | URL pattern |
|---------|-------------|
| Entity list | `/app/entities/<ns>/<entity>` |
| Filtered entity list | `/app/entities/<ns>/<entity>?filter.<attr>=<value>` |
| Record detail | `/app/entities/<ns>/<entity>/<id>` |
| Record edit form | `/app/entities/<ns>/<entity>/<id>/edit` |
| Entity operations dashboard | `/app/entities/<ns>/<entity>/dashboard` |
| Saved views | `/app/views/list` |
| Saved dashboards | `/app/views/dashboards` |

For GoliathOmics domain records, `<ns>` is `omics` (for example `/app/entities/omics/study`).

---

## 3. Lists and column filters

Opening an entity from the **Entities** group loads its list page, such as `/app/entities/omics/study`.

![Study entity list showing Study 79](images/operator-guide/02-study-list.png)

Each list page provides:

- **Header actions**: `Dashboard`, `Start guided workflow`, and `+ New <Entity>`.
- **Entity actions (`Meta.Methods`)**: where defined on the entity's Meta class (such as `omics/Study`), method buttons appear above the filter bar.
- **Filter bar**: a leading free-text search box (for example `Search Study...` or `Search Sequencing run...`) followed by typed column filter inputs (such as `Name`, `Status`, `Cfg Study Row Id`, `Customer Id`, `Run Count`, or `Study Id`), plus `Apply`, `Clear filters` (when filters are active), and `Refresh`.

### Typed URL column filters vs. free-text search

- **Typed column filters (`filter.<attr>=<value>`)** map directly to semantic attribute codes in the URL query string and filter on exact/typed attribute values. For example, `/app/entities/omics/sequencing_run?filter.study_id=79` sets the `Study Id` column filter to `79` and returns only runs linked to Study 79. These URLs are bookmarkable and shareable.
- **Free-text search** (`Search <Entity>...`) performs a general text match across searchable columns rather than targeting a single typed attribute or relation ID.

![Sequencing run list filtered by study_id=79 showing 6 runs](images/operator-guide/05-runs-filtered.png)

---

## 4. Record detail, related records, actions, and guided workflows

Click **Detail** on any row in an entity list to open `/app/entities/<ns>/<entity>/<id>`.

![Study 79 detail page with Record actions, Attributes, and Related records](images/operator-guide/03-study-detail.png)

The detail page has four main areas:

1. **Header controls**: `Dashboard`, `Start guided workflow`, and `Edit`.
2. **Record actions (`Meta.Methods`)**: typed methods bound to the entity's Meta class (for example `request_study_start`, `resolve_project`, `stability`, and other study methods on `omics/Study`).
3. **Attributes**: the record's fields and values, including UTC timestamps (`First Run Started At Utc`, `Last Run Completed At Utc`) and sensitivity tags where applicable.
4. **Related records**: tabs for every relation defined on the entity.

### Related records

![Study 79 related records tabs and Alignment results table](images/operator-guide/03b-study-related.png)

- **Direction arrows and counts**: tabs show both outgoing (`Alignment results → 6`, `Customer → 0`, `Samples → 1`, `Sequencing runs → 6`) and incoming (`← Alignment Results 6`, `← Customer 0`, `← Samples 1`, `← Sequencing Runs 6`) relations along with the current record count.
- **Join metadata**: the active tab displays direction, cardinality, role, target entity, and join condition (for example `Target: omics.alignment_result · Join study_id = study_id`).
- **Tab controls**: `Refresh` reloads the related list, `Link existing` attaches an existing record, `Create related` creates a new linked record, and `View →` opens the related record's detail page.

### Mutating data and role requirements

- **Record actions (`Meta.Methods`)**, **Start guided workflow**, **Link existing**, and **Create related** modify database state or enqueue workflow runs.
- Operators must hold a role with the required permissions for that action or entity in the active scope before invoking them.

---

## 5. Editing records

Click **Edit** from a record detail page (or navigate directly to `/app/entities/<ns>/<entity>/<id>/edit`) to open the typed edit form.

![Edit Study 79 form showing read-only Study Id key and typed fields](images/operator-guide/04-study-edit.png)

- **Read-only key fields**: primary/identity key fields are labeled `key` and rendered read-only (for example `Study Id` on Study 79).
- **Typed inputs**: text, numeric, relation selector (`Customer Id`), and `UTC` timestamp fields (`First Run Started At Utc`, `Last Run Completed At Utc`) are rendered according to their semantic attribute types.
- **Sensitive fields**: attributes tagged `sensitive` in the semantic catalog (such as `Sample Name` on `omics.sequencing_run`, shown in the walkthrough below) are badged `sensitive` in the UI and follow platform audit/handling rules.
- **Saving vs. Cancel**: click **Save changes** to persist updates. To leave the form without saving, use **Back to detail** in the top right (see [Known gaps](#10-known-gaps-as-of-2026-12-15) regarding the **Cancel** button).

---

## 6. Entity dashboards

Click **Dashboard** from an entity list or detail page (or open `/app/entities/<ns>/<entity>/dashboard`) to view the entity's operations dashboard backed by `platform/EntityDashboardTemplate`.

![Study Operations & Live Runs dashboard](images/operator-guide/08-study-dashboard.png)

![Sequencing Run Monitor & Alignments dashboard](images/operator-guide/09-run-dashboard.png)

Each entity dashboard includes:

- **Header and live stream indicator**: template title (for example `Study Operations & Live Runs` or `Sequencing Run Monitor & Alignments`), `Live (SSE)` connection badge with the `Last event` UTC timestamp, template selector, `Start guided workflow`, and `Configure template`.
- **Counts by State**: record totals grouped by the template's state/grouping field (for example `1 total` grouped by `status` → `published: 1` on Study; `6 total` grouped by `study_id` on Sequencing run).
- **Live Run Monitor**: shows currently active workflow runs for the entity. When it reads **`0 active` — `No active workflow runs right now.`**, the SSE stream is connected and no workflow run is currently executing for this entity.
- **Recent Workflow Runs**: shows guided workflow runs recorded for the entity (`No guided workflow runs recorded for this entity yet.` when none have been run).
- **Final Results / Analysis**: related-record table showing downstream results (for example the 6 sequencing runs `3324`–`3329` on the Study dashboard, and the 6 alignment results `3330`–`3335` on the Sequencing run dashboard).

---

## 7. Saved views and dashboards

Navigate to **Views & dashboards → Views** (`/app/views/list`) or **Dashboards** (`/app/views/dashboards`). For generic tree-editor mechanics, see the [GoliathApp Operator Portal Guide](https://github.com/Goliath-Research/GoliathApp/blob/main/docs/operator-portal-guide.md).

### Saved views (`/app/views/list`)

![Saved views list showing 21 views including 7 omics views](images/operator-guide/10-views-list.png)

Production currently ships **21 saved views**, **7 of them in the `omics` namespace** (visibility `scope`):

| View title | Source | Notes |
|------------|--------|-------|
| `Customers` | `omics.customer.list` | Organization-scoped omics customers |
| `Lab batches` | `omics.lab_batch.list` | Processing lab batches filterable by lab |
| `Samples` | `omics.sample.list` | Clinical samples filterable by customer, patient, or disease (omits sensitive clinical attributes) |
| `Alignment results by run` | `omics.alignment_result.list` | Alignment results filterable by sequencing run, study, or engine (omits sensitive `sample_name` and internal storage paths) |
| `Sequencing runs by study` | `omics.sequencing_run.list` | Sequencing runs filterable by study, sample, or lab batch (omits sensitive `sample_name`) |
| `Runs per study` | `omics.study.list` | Run counts per study rendered as a bar chart |
| `Studies` | `omics.study.list` | Studies ordered by lifecycle state with run counts and UTC completion timestamps |

Click **View** on any row to open its live preview drawer, such as `Sequencing runs by study` showing all 6 rows (`3324`–`3329`):

![Sequencing runs by study live preview with 6 rows](images/operator-guide/11-view-preview.png)

### Dashboards (`/app/views/dashboards`)

![Dashboards list showing Inventory, Platform Operations, and Omics operations](images/operator-guide/12-dashboards.png)

Production currently ships **3 dashboards**: `Inventory` (4 widgets), `Platform Operations` (9 widgets), and **`Omics operations`** (4 widgets). Clicking **View** on `Omics operations` renders its 4 widgets with live data (`Studies by state`, `Runs per study`, `Recent sequencing runs`, and `Recent alignment results by engine`):

![Omics operations dashboard rendering with data](images/operator-guide/13-dashboard-omics-ops.png)

### Editing views and dashboards with the Tree editor

Click **Edit** on a saved view or dashboard (or **Edit layout** from a dashboard view) to open the editor drawer.

![Sequencing runs by study view editor Tree tab with node context menu](images/operator-guide/11b-view-tree.png)

![Omics operations dashboard editor Tree tab with root Add child submenu](images/operator-guide/14-dashboard-tree.png)

- **Context menus with allowed child types only**: opening a node's menu (`...` or `+`) offers only child node types valid at that position. On the dashboard root, `Add child` offers `Filters`, `Section`, `Tabs`, and `Row`. On leaf nodes (such as a `Field` in a view), `Add child` is disabled.
- **Node actions**: menus provide `Edit parameters`, `Add sibling`, `Move up`, `Move down`, `Move to...`, and `Delete`.
- **12-column row width**: each `Row` holds up to 12 grid columns (for example two `w6` widgets occupy `12/12`). When a row is full, `Add child` is disabled with the inline reason **`Row is full (12/12 columns)`**:

![Dashboard Row context menu with Add child disabled because Row is full (12/12 columns)](images/operator-guide/14b-row-full.png)

- **Keyboard handling**: pressing `Escape` closes only the open context menu without dismissing the editor drawer.
- **Diagram view**: click **Diagram** next to **Tree** in the layout toolbar to inspect the same structure as a node-link diagram:

![Dashboard layout Diagram view showing Omics operations root, rows, and widgets](images/operator-guide/15-dashboard-diagram.png)

- **Advanced tab**: switch from the **Tree** tab to the **Advanced** tab for classic layout editing.
- **Permissions and shared impact**: saving (`Save dashboard`, `Save dashboard layout`) or deleting (`Delete`, `Delete dashboard`) modifies shared production Meta objects visible to everyone in the scope and requires the appropriate role.

---

## 8. Worked walkthrough: Study 79 → Run 3324 → Alignment 3330 → Views & Dashboard

This walkthrough traces a real production canary study across the entity pages, saved view, and operations dashboard.

1. **Start at the Study list** (`/app/entities/omics/study`, shown in `02-study-list.png`):
   - Locate Study `79` (`SamplePrep_e2e_clara_linear_canary`), status `published`, `Study Version` `1`, `Cfg Study Row Id` `2`, `Run Count` `6`, description `WGBS linear on Clara Parabricks, buffy coat, chr1+chr21, CG context`.
2. **Open Study 79 detail** (`/app/entities/omics/study/79`, shown in `03-study-detail.png` and `03b-study-related.png`):
   - Inspect attributes: `First Run Started At Utc` is `2026-10-20T23:11:50Z` and `Last Run Completed At Utc` is `2026-10-21T19:10:20Z`.
   - Confirm related record counts: `Alignment results → 6`, `Customer → 0`, `Samples → 1`, `Sequencing runs → 6`.
3. **Filter Sequencing runs by Study 79** (`/app/entities/omics/sequencing_run?filter.study_id=79`, shown in `05-runs-filtered.png`):
   - The list returns 6 records: Sequencing Run IDs `3324` through `3329` (`Workflow Instance Id` `7` through `12`), all for `Sample Id` `3311` (`canary-SRR28293403-linear-subset`) and `Run Accession` `SRR28293403`.
4. **Open Sequencing run 3324 detail** (`/app/entities/omics/sequencing_run/3324`):

   ![Sequencing run 3324 detail showing sensitive Sample Name and related records](images/operator-guide/06-run-detail.png)

   - Attributes show `Sequencing Run Id` `3324`, `Source Node Execution Id` `118`, `Workflow Instance Id` `7`, `Sample Name` `canary-SRR28293403-linear-subset` (tagged `sensitive`), `Sample Id` `3311`, `Study Id` `79`, `Run Accession` `SRR28293403`, `Fastq Count` `2`, and `Ingested At Utc` `2026-10-20T23:12:02Z`.
   - Related records tabs show `Alignment results → 1`, `Lab batch → 0`, `Sample → 1`, `Study → 1` (and matching incoming counts).
5. **Filter Alignment results by Sequencing run 3324** (`/app/entities/omics/alignment_result?filter.sequencing_run_id=3324`):

   ![Alignment result list filtered by sequencing_run_id=3324 showing alignment 3330](images/operator-guide/07-alignments-filtered.png)

   - Returns 1 record: `Alignment Result Id` `3330`, `Source Node Execution Id` `123`, `Workflow Instance Id` `7`, `Sample Name` `canary-SRR28293403-linear-subset`, `Sample Id` `3311`, `Study Id` `79`, `Sequencing Run Id` `3324`, and `Aligner Action` `sample.parabricks_fq2bam`.
6. **Open the `Sequencing runs by study` saved view** (`/app/views/list` → click **View** on `Sequencing runs by study`, shown in `11-view-preview.png`):
   - Displays all 6 runs (`3329` down to `3324`) for Study `79` and Sample `3311` with `Accession` `SRR28293403`, `FASTQ Files` `2`, and UTC `Ingested (UTC)` timestamps (omitting sensitive `sample_name`).
7. **Open the `Omics operations` dashboard** (`/app/views/dashboards` → click **View** on `Omics operations`, shown in `13-dashboard-omics-ops.png`):
   - Displays Study `79` in `Studies by state`, its run count in the `Runs per study` bar chart, runs `3324`–`3329` in `Recent sequencing runs`, and alignments `3330`–`3335` (`parabricks`, `sample.parabricks_fq2bam`) in `Recent alignment results by engine`.

---

## 9. How this data gets into PostgreSQL

The semantic entities, Meta classes, relations, dashboard templates, the 7 omics saved views, and the `Omics operations` dashboard are populated in PostgreSQL by the official GoliathApp and GoliathOmics schema and seed pipeline. See [Populating the PostgreSQL database (Path B)](architecture/database-population.md#path-b-developer-apply-from-git-checkouts-no-release-tarball) for the full procedure.

1. **Take a Neon backup branch first** before applying schema or seed changes to any shared or production database.
2. **Apply GoliathApp platform schema and seeds** (from `GoliathApp/workflow_engine/sql_pg`):
   - `bash apply_schema.sh`
   - `python3 seed_semantic_catalog.py`
   - `python3 seed_action_catalog.py --use-db`
   - `psql -v ON_ERROR_STOP=1 -f seed_platform_nav_tree.sql`
   - `psql -v ON_ERROR_STOP=1 -f seed_portal_wf_step_tree.sql`
   - `psql -v ON_ERROR_STOP=1 -f seed_portal_dashboard_tree.sql`
3. **Apply GoliathOmics domain DDL and seeds** (from the GoliathOmics repository root):
   ```bash
   bash scripts/apply_domain_schema.sh
   python3 -m goliath_omics.seed.meta_classes
   python3 -m goliath_omics.seed.semantic_catalog
   ```
   `python3 -m goliath_omics.seed.semantic_catalog` registers the `omics` semantic entities, attributes, sensitivity tags, relations, and bindings, and also seeds the 7 omics saved views and the `Omics operations` dashboard (via `goliath_omics.seed.views_dashboards`).

**Never run `platform_host_e2e_pg_seed.py` on production.** It is an end-to-end test seed only.

---

## 10. Known gaps (as of 2026-12-15)

- **`lab_batch` ↔ `sample` relations lack a `source_attribute_code`**: the relation definitions between `omics.lab_batch` and `omics.sample` in `src/goliath_omics/semantic/catalog.py` do not yet specify a `source_attribute_code`.
- **Edit page `Cancel` button**: clicking `Cancel` on `/app/entities/<ns>/<entity>/<id>/edit` does not navigate away from the edit form; use **Back to detail** instead.
- **Narrow `Studies by state` widget**: on the `Omics operations` dashboard, the `Studies by state` table widget is narrow and requires horizontal scrolling to read all columns.
- **Empty live run panels on entity dashboards**: entity dashboards (`Study Operations & Live Runs`, `Sequencing Run Monitor & Alignments`) currently show `0 active` workflow runs and no guided workflow runs recorded yet.
- **Sequencing-run dashboard `Counts by State` formatting**: the `Counts by State` card says `Grouped by study_id` and renders the study ID run together with the count (`796` is study `79` with count `6`).
- **Duplicate alignment-result tabs on Study 79**: alignment results appear twice in Study `79`'s related records — once in the forward direction (`Alignment results → 6`) and once in the reverse direction (`← Alignment Results 6`) — showing the same 6 rows.
