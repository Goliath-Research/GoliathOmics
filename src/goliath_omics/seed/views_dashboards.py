"""Seed idempotent omics saved views (platform/OperatorView) and dashboards (platform/Dashboard).

Populates portal.operator_view, portal.operator_dashboard, portal.operator_dashboard_widget,
and syncs their backing Meta objects via GoliathApp's portal.fn_operator_view_sync_meta and
portal.fn_operator_dashboard_sync_meta for each existing active organization scope.

Never invents tenants, organizations, scopes, or users: if no active organization scope
or active user exists yet, seeding is a clean no-op.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import sys
from typing import Any, Literal

Visibility = Literal["scope", "organization", "private"]
ColumnFormat = Literal["text", "number", "date", "currency"]
FilterOperator = Literal[
    "eq",
    "neq",
    "contains",
    "starts_with",
    "gt",
    "gte",
    "lt",
    "lte",
    "is_null",
]
SortDirection = Literal["asc", "desc"]
VisualizationType = Literal["table", "bar", "line", "pie", "kpi"]

SUPPORTED_VIZ_TYPES: frozenset[str] = frozenset({"table", "bar", "line", "pie", "kpi"})
SUPPORTED_FILTER_OPS: frozenset[str] = frozenset(
    {"eq", "neq", "contains", "starts_with", "gt", "gte", "lt", "lte", "is_null"}
)


@dataclass(frozen=True)
class SavedViewColumnSpec:
    field: str
    label: str
    format: ColumnFormat = "text"

    def to_dict(self) -> dict[str, str]:
        return {"field": self.field, "label": self.label, "format": self.format}


@dataclass(frozen=True)
class SavedViewFilterSpec:
    field: str
    operator: FilterOperator = "eq"
    value: str | int | float | bool = ""

    def to_dict(self) -> dict[str, Any]:
        return {"field": self.field, "operator": self.operator, "value": self.value}


@dataclass(frozen=True)
class SavedViewSortSpec:
    field: str
    direction: SortDirection = "asc"

    def to_dict(self) -> dict[str, str]:
        return {"field": self.field, "direction": self.direction}


@dataclass(frozen=True)
class SavedViewVisualizationSpec:
    type: VisualizationType = "table"
    category_field: str | None = None
    value_field: str | None = None
    series_field: str | None = None

    def to_dict(self) -> dict[str, str]:
        out: dict[str, str] = {"type": self.type}
        if self.category_field is not None:
            out["categoryField"] = self.category_field
        if self.value_field is not None:
            out["valueField"] = self.value_field
        if self.series_field is not None:
            out["seriesField"] = self.series_field
        return out


@dataclass(frozen=True)
class SavedViewSpec:
    title: str
    description: str
    semantic_request_code: str
    columns: tuple[SavedViewColumnSpec, ...]
    filters: tuple[SavedViewFilterSpec, ...] = ()
    sort: tuple[SavedViewSortSpec, ...] = ()
    group_by: tuple[str, ...] = ()
    limit: int = 100
    visualization: SavedViewVisualizationSpec = SavedViewVisualizationSpec()
    visibility: Visibility = "scope"
    semantic_request_version: str = "1"

    def definition_dict(self) -> dict[str, Any]:
        return {
            "columns": [c.to_dict() for c in self.columns],
            "filters": [f.to_dict() for f in self.filters],
            "sort": [s.to_dict() for s in self.sort],
            "groupBy": list(self.group_by),
            "aggregations": [],
            "limit": self.limit,
            "visualization": self.visualization.to_dict(),
            "visibility": self.visibility,
        }


@dataclass(frozen=True)
class DashboardWidgetSpec:
    view_title: str
    widget_title: str
    sort_order: int
    column_span: int
    grid_x: int
    grid_y: int
    grid_w: int
    grid_h: int
    viz_override: SavedViewVisualizationSpec | None = None

    def viz_override_dict(self) -> dict[str, str]:
        return self.viz_override.to_dict() if self.viz_override is not None else {}


@dataclass(frozen=True)
class DashboardSpec:
    title: str
    description: str
    widgets: tuple[DashboardWidgetSpec, ...]
    visibility: Visibility = "scope"
    dashboard_filters: tuple[SavedViewFilterSpec, ...] = ()

    def layout_dict(self) -> dict[str, Any]:
        return {
            "dashboardFilters": [f.to_dict() for f in self.dashboard_filters],
        }


OMICS_SAVED_VIEWS: tuple[SavedViewSpec, ...] = (
    SavedViewSpec(
        title="Studies",
        description=(
            "Studies ordered by lifecycle state with run counts and UTC completion timestamps."
        ),
        semantic_request_code="omics.study.list",
        columns=(
            SavedViewColumnSpec("study_id", "Study ID", "number"),
            SavedViewColumnSpec("name", "Study", "text"),
            SavedViewColumnSpec("status", "Status", "text"),
            SavedViewColumnSpec("study_version", "Version", "text"),
            SavedViewColumnSpec("customer_id", "Customer ID", "number"),
            SavedViewColumnSpec("run_count", "Runs", "number"),
            SavedViewColumnSpec("last_run_completed_at_utc", "Last Run Completed (UTC)", "date"),
        ),
        filters=(
            SavedViewFilterSpec("status", "eq", ""),
            SavedViewFilterSpec("customer_id", "eq", ""),
        ),
        sort=(
            SavedViewSortSpec("status", "asc"),
            SavedViewSortSpec("name", "asc"),
        ),
        group_by=("status",),
        limit=100,
        visualization=SavedViewVisualizationSpec(type="table"),
        visibility="scope",
    ),
    SavedViewSpec(
        title="Runs per study",
        description="Run counts per study rendered as a bar chart.",
        semantic_request_code="omics.study.list",
        columns=(
            SavedViewColumnSpec("name", "Study", "text"),
            SavedViewColumnSpec("run_count", "Runs", "number"),
            SavedViewColumnSpec("status", "Status", "text"),
            SavedViewColumnSpec("study_id", "Study ID", "number"),
        ),
        filters=(
            SavedViewFilterSpec("status", "eq", ""),
            SavedViewFilterSpec("customer_id", "eq", ""),
        ),
        sort=(
            SavedViewSortSpec("run_count", "desc"),
            SavedViewSortSpec("name", "asc"),
        ),
        limit=50,
        visualization=SavedViewVisualizationSpec(
            type="bar",
            category_field="name",
            value_field="run_count",
        ),
        visibility="scope",
    ),
    SavedViewSpec(
        title="Sequencing runs by study",
        description=(
            "Sequencing runs filterable by study, sample, or lab batch "
            "(omits sensitive sample_name)."
        ),
        semantic_request_code="omics.sequencing_run.list",
        columns=(
            SavedViewColumnSpec("sequencing_run_id", "Run ID", "number"),
            SavedViewColumnSpec("sample_code", "Sample Code", "text"),
            SavedViewColumnSpec("run_accession", "Accession", "text"),
            SavedViewColumnSpec("study_id", "Study ID", "number"),
            SavedViewColumnSpec("sample_id", "Sample ID", "number"),
            SavedViewColumnSpec("lab_batch_id", "Lab Batch ID", "number"),
            SavedViewColumnSpec("fastq_count", "FASTQ Files", "number"),
            SavedViewColumnSpec("ingested_at_utc", "Ingested (UTC)", "date"),
        ),
        filters=(
            SavedViewFilterSpec("study_id", "eq", ""),
            SavedViewFilterSpec("sample_id", "eq", ""),
            SavedViewFilterSpec("lab_batch_id", "eq", ""),
        ),
        sort=(
            SavedViewSortSpec("ingested_at_utc", "desc"),
            SavedViewSortSpec("sequencing_run_id", "desc"),
        ),
        limit=100,
        visualization=SavedViewVisualizationSpec(type="table"),
        visibility="scope",
    ),
    SavedViewSpec(
        title="Alignment results by run",
        description=(
            "Alignment results filterable by sequencing run, study, or engine "
            "(omits sensitive sample_name and internal storage paths)."
        ),
        semantic_request_code="omics.alignment_result.list",
        columns=(
            SavedViewColumnSpec("alignment_result_id", "Alignment ID", "number"),
            SavedViewColumnSpec("sample_code", "Sample Code", "text"),
            SavedViewColumnSpec("sequencing_run_id", "Run ID", "number"),
            SavedViewColumnSpec("study_id", "Study ID", "number"),
            SavedViewColumnSpec("sample_id", "Sample ID", "number"),
            SavedViewColumnSpec("align_engine", "Engine", "text"),
            SavedViewColumnSpec("aligner_action", "Aligner Action", "text"),
            SavedViewColumnSpec("completed_at_utc", "Completed (UTC)", "date"),
        ),
        filters=(
            SavedViewFilterSpec("sequencing_run_id", "eq", ""),
            SavedViewFilterSpec("study_id", "eq", ""),
            SavedViewFilterSpec("align_engine", "eq", ""),
        ),
        sort=(
            SavedViewSortSpec("completed_at_utc", "desc"),
            SavedViewSortSpec("alignment_result_id", "desc"),
        ),
        limit=100,
        visualization=SavedViewVisualizationSpec(type="table"),
        visibility="scope",
    ),
    SavedViewSpec(
        title="Samples",
        description=(
            "Clinical samples filterable by customer, patient, or disease "
            "(omits sensitive clinical attributes)."
        ),
        semantic_request_code="omics.sample.list",
        columns=(
            SavedViewColumnSpec("sample_id", "Sample ID", "number"),
            SavedViewColumnSpec("sample_code", "Sample Code", "text"),
            SavedViewColumnSpec("patient_id", "Patient ID", "number"),
            SavedViewColumnSpec("customer_id", "Customer ID", "number"),
            SavedViewColumnSpec("disease_id", "Disease ID", "number"),
        ),
        filters=(
            SavedViewFilterSpec("customer_id", "eq", ""),
            SavedViewFilterSpec("patient_id", "eq", ""),
            SavedViewFilterSpec("disease_id", "eq", ""),
        ),
        sort=(SavedViewSortSpec("sample_id", "desc"),),
        limit=100,
        visualization=SavedViewVisualizationSpec(type="table"),
        visibility="scope",
    ),
    SavedViewSpec(
        title="Lab batches",
        description="Processing lab batches filterable by lab.",
        semantic_request_code="omics.lab_batch.list",
        columns=(
            SavedViewColumnSpec("lab_batch_id", "Batch ID", "number"),
            SavedViewColumnSpec("name", "Batch", "text"),
            SavedViewColumnSpec("lab_id", "Lab ID", "number"),
        ),
        filters=(SavedViewFilterSpec("lab_id", "eq", ""),),
        sort=(SavedViewSortSpec("lab_batch_id", "desc"),),
        limit=100,
        visualization=SavedViewVisualizationSpec(type="table"),
        visibility="scope",
    ),
    SavedViewSpec(
        title="Customers",
        description="Organization-scoped omics customers.",
        semantic_request_code="omics.customer.list",
        columns=(
            SavedViewColumnSpec("customer_id", "Customer ID", "number"),
            SavedViewColumnSpec("name", "Customer", "text"),
            SavedViewColumnSpec("organization_id", "Organization ID", "number"),
        ),
        filters=(SavedViewFilterSpec("organization_id", "eq", ""),),
        sort=(SavedViewSortSpec("name", "asc"),),
        limit=100,
        visualization=SavedViewVisualizationSpec(type="table"),
        visibility="scope",
    ),
)

OMICS_DASHBOARDS: tuple[DashboardSpec, ...] = (
    DashboardSpec(
        title="Omics operations",
        description=(
            "Operational overview of studies by state, runs per study, "
            "recent sequencing runs, and recent alignment results by engine."
        ),
        visibility="scope",
        widgets=(
            DashboardWidgetSpec(
                view_title="Studies",
                widget_title="Studies by state",
                sort_order=10,
                column_span=1,
                grid_x=0,
                grid_y=0,
                grid_w=6,
                grid_h=3,
                viz_override=SavedViewVisualizationSpec(type="table"),
            ),
            DashboardWidgetSpec(
                view_title="Runs per study",
                widget_title="Runs per study",
                sort_order=20,
                column_span=1,
                grid_x=6,
                grid_y=0,
                grid_w=6,
                grid_h=3,
                viz_override=SavedViewVisualizationSpec(
                    type="bar",
                    category_field="name",
                    value_field="run_count",
                ),
            ),
            DashboardWidgetSpec(
                view_title="Sequencing runs by study",
                widget_title="Recent sequencing runs",
                sort_order=30,
                column_span=1,
                grid_x=0,
                grid_y=3,
                grid_w=6,
                grid_h=3,
                viz_override=SavedViewVisualizationSpec(type="table"),
            ),
            DashboardWidgetSpec(
                view_title="Alignment results by run",
                widget_title="Recent alignment results by engine",
                sort_order=40,
                column_span=1,
                grid_x=6,
                grid_y=3,
                grid_w=6,
                grid_h=3,
                viz_override=SavedViewVisualizationSpec(type="table"),
            ),
        ),
    ),
)


def _connect():
    import psycopg

    return psycopg.connect(
        host=os.environ["PGHOST"],
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ["PGDATABASE"],
        user=os.environ["PGUSER"],
        password=os.environ.get("PGPASSWORD"),
    )


def _operator_views_available(cur) -> bool:
    cur.execute(
        """
        SELECT to_regclass('portal.operator_view') IS NOT NULL
           AND to_regclass('portal.operator_dashboard') IS NOT NULL
           AND to_regclass('portal.operator_dashboard_widget') IS NOT NULL
           AND to_regclass('"RBAC"."Scopes"') IS NOT NULL
           AND to_regclass('"RBAC"."Users"') IS NOT NULL
           AND to_regprocedure(
                 'portal.fn_operator_view_sync_meta(integer,bigint,text,text,text,text,jsonb,text)'
               ) IS NOT NULL
           AND to_regprocedure(
                 'portal.fn_operator_dashboard_sync_meta(integer,bigint,text,text,jsonb,text)'
               ) IS NOT NULL
        """
    )
    row = cur.fetchone()
    return bool(row and row[0])


def _resolve_scope_owner_user_id(cur, scope_id: int, org_id: int | None) -> int | None:
    """Pick an existing active user for created_by_user_id without inventing any user."""
    cur.execute(
        """
        SELECT u."ID"
        FROM "RBAC"."UserRoleGrants" g
        INNER JOIN "RBAC"."Users" u ON u."ID" = g."UserID"
        WHERE g."ScopeID" = %s
          AND g."Active" = true
          AND u."Active" = 1
        ORDER BY u."ID"
        LIMIT 1
        """,
        (scope_id,),
    )
    row = cur.fetchone()
    if row is not None:
        return int(row[0])

    if org_id is not None:
        cur.execute(
            """
            SELECT u."ID"
            FROM portal."OrganizationMembers" m
            INNER JOIN "RBAC"."Users" u ON u."ID" = m."UserID"
            WHERE m."OrganizationID" = %s
              AND u."Active" = 1
            ORDER BY u."ID"
            LIMIT 1
            """,
            (org_id,),
        )
        row = cur.fetchone()
        if row is not None:
            return int(row[0])

    cur.execute(
        """
        SELECT u."ID"
        FROM "RBAC"."Users" u
        WHERE u."Active" = 1
        ORDER BY u."ID"
        LIMIT 1
        """
    )
    row = cur.fetchone()
    return int(row[0]) if row is not None else None


def seed_views_and_dashboards(cur) -> int:
    """Idempotently upsert omics saved views and dashboards for all active organization scopes.

    Returns the number of views and dashboards upserted across all scopes.
    """
    if not _operator_views_available(cur):
        return 0

    cur.execute(
        """
        SELECT s."ScopeID", s."OrganizationID"
        FROM "RBAC"."Scopes" s
        WHERE s."ScopeType" = 'organization'
          AND s."Active" = true
        ORDER BY s."ScopeID"
        """
    )
    scopes = cur.fetchall()
    if not scopes:
        return 0

    count = 0
    for scope_row in scopes:
        scope_id = int(scope_row[0])
        org_id = int(scope_row[1]) if scope_row[1] is not None else None
        user_id = _resolve_scope_owner_user_id(cur, scope_id, org_id)
        if user_id is None:
            continue

        view_ids_by_title: dict[str, int] = {}
        for view in OMICS_SAVED_VIEWS:
            params_payload = json.dumps(view.definition_dict(), sort_keys=True)
            cur.execute(
                """
                SELECT id
                FROM portal.operator_view
                WHERE scope_id = %s
                  AND title = %s
                  AND semantic_request_code = %s
                ORDER BY id
                LIMIT 1
                """,
                (scope_id, view.title, view.semantic_request_code),
            )
            existing = cur.fetchone()
            if existing is None:
                cur.execute(
                    """
                    INSERT INTO portal.operator_view (
                      scope_id,
                      created_by_user_id,
                      title,
                      description,
                      semantic_request_code,
                      semantic_request_version,
                      meta_class_name,
                      params_json,
                      visibility,
                      created_at_utc,
                      updated_at_utc
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, NULL, %s::jsonb, %s, now(), now())
                    RETURNING id
                    """,
                    (
                        scope_id,
                        user_id,
                        view.title,
                        view.description,
                        view.semantic_request_code,
                        view.semantic_request_version,
                        params_payload,
                        view.visibility,
                    ),
                )
                inserted = cur.fetchone()
                assert inserted is not None
                view_id = int(inserted[0])
            else:
                view_id = int(existing[0])
                cur.execute(
                    """
                    UPDATE portal.operator_view
                    SET description = %s,
                        semantic_request_version = %s,
                        meta_class_name = NULL,
                        params_json = %s::jsonb,
                        visibility = %s,
                        updated_at_utc = now()
                    WHERE id = %s
                      AND (
                        description IS DISTINCT FROM %s
                        OR semantic_request_version IS DISTINCT FROM %s
                        OR meta_class_name IS NOT NULL
                        OR params_json IS DISTINCT FROM %s::jsonb
                        OR visibility IS DISTINCT FROM %s
                      )
                    """,
                    (
                        view.description,
                        view.semantic_request_version,
                        params_payload,
                        view.visibility,
                        view_id,
                        view.description,
                        view.semantic_request_version,
                        params_payload,
                        view.visibility,
                    ),
                )

            cur.execute(
                """
                SELECT portal.fn_operator_view_sync_meta(
                  %s, %s, %s, %s, %s, NULL, %s::jsonb, %s
                )
                """,
                (
                    scope_id,
                    view_id,
                    view.title,
                    view.description,
                    view.semantic_request_code,
                    params_payload,
                    view.visibility,
                ),
            )
            view_ids_by_title[view.title] = view_id
            count += 1

        for dashboard in OMICS_DASHBOARDS:
            layout_payload = json.dumps(dashboard.layout_dict(), sort_keys=True)
            cur.execute(
                """
                SELECT id
                FROM portal.operator_dashboard
                WHERE scope_id = %s
                  AND title = %s
                ORDER BY id
                LIMIT 1
                """,
                (scope_id, dashboard.title),
            )
            existing_dash = cur.fetchone()
            if existing_dash is None:
                cur.execute(
                    """
                    INSERT INTO portal.operator_dashboard (
                      scope_id,
                      created_by_user_id,
                      title,
                      description,
                      layout_json,
                      visibility,
                      created_at_utc,
                      updated_at_utc
                    )
                    VALUES (%s, %s, %s, %s, %s::jsonb, %s, now(), now())
                    RETURNING id
                    """,
                    (
                        scope_id,
                        user_id,
                        dashboard.title,
                        dashboard.description,
                        layout_payload,
                        dashboard.visibility,
                    ),
                )
                inserted_dash = cur.fetchone()
                assert inserted_dash is not None
                dashboard_id = int(inserted_dash[0])
            else:
                dashboard_id = int(existing_dash[0])
                cur.execute(
                    """
                    UPDATE portal.operator_dashboard
                    SET description = %s,
                        layout_json = %s::jsonb,
                        visibility = %s,
                        updated_at_utc = now()
                    WHERE id = %s
                      AND (
                        description IS DISTINCT FROM %s
                        OR layout_json IS DISTINCT FROM %s::jsonb
                        OR visibility IS DISTINCT FROM %s
                      )
                    """,
                    (
                        dashboard.description,
                        layout_payload,
                        dashboard.visibility,
                        dashboard_id,
                        dashboard.description,
                        layout_payload,
                        dashboard.visibility,
                    ),
                )

            cur.execute(
                """
                SELECT portal.fn_operator_dashboard_sync_meta(
                  %s, %s, %s, %s, %s::jsonb, %s
                )
                """,
                (
                    scope_id,
                    dashboard_id,
                    dashboard.title,
                    dashboard.description,
                    layout_payload,
                    dashboard.visibility,
                ),
            )

            for widget in dashboard.widgets:
                widget_view_id = view_ids_by_title[widget.view_title]
                viz_payload = json.dumps(widget.viz_override_dict(), sort_keys=True)
                cur.execute(
                    """
                    INSERT INTO portal.operator_dashboard_widget (
                      dashboard_id,
                      view_id,
                      sort_order,
                      column_span,
                      grid_x,
                      grid_y,
                      grid_w,
                      grid_h,
                      widget_title,
                      viz_override_json
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (dashboard_id, view_id) DO UPDATE SET
                      sort_order = EXCLUDED.sort_order,
                      column_span = EXCLUDED.column_span,
                      grid_x = EXCLUDED.grid_x,
                      grid_y = EXCLUDED.grid_y,
                      grid_w = EXCLUDED.grid_w,
                      grid_h = EXCLUDED.grid_h,
                      widget_title = EXCLUDED.widget_title,
                      viz_override_json = EXCLUDED.viz_override_json
                    """,
                    (
                        dashboard_id,
                        widget_view_id,
                        widget.sort_order,
                        widget.column_span,
                        widget.grid_x,
                        widget.grid_y,
                        widget.grid_w,
                        widget.grid_h,
                        widget.widget_title,
                        viz_payload,
                    ),
                )
            count += 1

    return count


def seed(conn) -> int:
    with conn.cursor() as cur:
        count = seed_views_and_dashboards(cur)
    conn.commit()
    return count


def main() -> int:
    if not os.environ.get("PGHOST"):
        print("Set PGHOST/PGDATABASE/PGUSER for goliath-omics-seed-views", file=sys.stderr)
        return 2
    with _connect() as conn:
        n = seed(conn)
    print(f"Seeded {n} omics operator view/dashboard objects")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
