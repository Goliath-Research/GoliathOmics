"""Tests for seeded omics saved views (platform/OperatorView) and dashboards (platform/Dashboard)."""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from pathlib import Path
from shutil import which
from typing import Any

import psycopg
import pytest
from pydantic import ValidationError

from goliath_omics.seed.meta_classes import seed as seed_omics_meta_classes
from goliath_omics.seed.semantic_catalog import seed as seed_omics_semantic
from goliath_omics.seed.views_dashboards import (
    OMICS_DASHBOARDS,
    OMICS_SAVED_VIEWS,
    SUPPORTED_FILTER_OPS,
    SUPPORTED_VIZ_TYPES,
    seed_views_and_dashboards,
)
from goliath_omics.semantic.catalog import SEMANTIC_CATALOG, SEMANTIC_REQUESTS

REPO_ROOT = Path(__file__).resolve().parents[1]
DOMAIN_APPLY = REPO_ROOT / "scripts" / "apply_domain_schema.sh"
TEST_DB = "goliath_omics_views_dashboards_test"


def _app_sql_dir() -> Path | None:
    override = os.environ.get("GOLIATH_APP_SQL_DIR")
    if override and Path(override).is_dir():
        return Path(override)
    for candidate in (
        REPO_ROOT / "_goliathapp" / "workflow_engine" / "sql_pg",
        REPO_ROOT / "_goliathapp_portal" / "workflow_engine" / "sql_pg",
        Path("/tmp/goliathapp/workflow_engine/sql_pg"),
    ):
        if candidate.is_dir():
            return candidate
    return None


def _pg_env(dbname: str = "postgres") -> dict[str, str]:
    env = os.environ.copy()
    env["PGHOST"] = os.environ.get("POSTGRES_HOST", env.get("PGHOST", "localhost"))
    env["PGPORT"] = os.environ.get("POSTGRES_PORT", env.get("PGPORT", "5432"))
    env["PGUSER"] = os.environ.get("POSTGRES_USER", env.get("PGUSER", "postgres"))
    env["PGPASSWORD"] = os.environ.get("POSTGRES_PASSWORD", env.get("PGPASSWORD", "methyl"))
    env["PGDATABASE"] = dbname
    return env


def _psql(sql: str, env: dict[str, str]) -> str:
    proc = subprocess.run(
        ["psql", "-q", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", sql],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr or proc.stdout)
    return proc.stdout.strip()


def _sample_param_value(prop_schema: dict[str, Any], org_id: int = 1) -> Any:
    """Return a valid typed sample value for a JSON Schema property."""
    base_type: Any = prop_schema.get("type")
    if isinstance(base_type, list):
        base_type = next((t for t in base_type if t != "null"), "string")
    elif base_type is None and isinstance(prop_schema.get("anyOf"), list):
        for item in prop_schema["anyOf"]:
            if isinstance(item, dict) and item.get("type") != "null":
                base_type = item.get("type")
                break
    if base_type == "integer":
        return org_id
    if base_type == "number":
        return 1.0
    if base_type == "boolean":
        return True
    return "published"


# ---------------------------------------------------------------------------
# Unit tests (no PostgreSQL required)
# ---------------------------------------------------------------------------


def test_seeded_views_reference_declared_list_requests_and_valid_params() -> None:
    req_by_code = {req.request_code: req for req in SEMANTIC_REQUESTS}
    entity_by_code = {entity.code: entity for entity in SEMANTIC_CATALOG}
    assert len(OMICS_SAVED_VIEWS) >= 6

    seen_titles: set[str] = set()
    for view in OMICS_SAVED_VIEWS:
        assert view.title not in seen_titles, f"duplicate view title: {view.title}"
        seen_titles.add(view.title)

        assert view.semantic_request_code in req_by_code, (
            f"undeclared request {view.semantic_request_code}"
        )
        assert view.semantic_request_code.endswith(".list"), (
            f"view {view.title!r} must use a list request, got {view.semantic_request_code}"
        )
        assert view.visibility == "scope"
        assert isinstance(view.limit, int) and 1 <= view.limit <= 500
        assert view.visualization.type in SUPPORTED_VIZ_TYPES

        req = req_by_code[view.semantic_request_code]
        entity = entity_by_code[req.entity_code]
        attr_sensitivity = {attr.code: attr.sensitivity for attr in entity.attributes}

        row_props = req.result_row_model.model_json_schema(mode="serialization").get(
            "properties", {}
        )
        param_props = req.params_model.model_json_schema(mode="serialization").get(
            "properties", {}
        )

        # Columns must exist on the row model and exclude sensitive/restricted/internal fields.
        assert len(view.columns) > 0
        for col in view.columns:
            assert col.field in row_props, (
                f"view {view.title!r} column {col.field!r} missing from {req.request_code}"
            )
            sensitivity = attr_sensitivity.get(col.field, "none")
            assert sensitivity == "none", (
                f"view {view.title!r} exposes {sensitivity!r} attribute {col.field!r}"
            )

        # Filters must use real declared params and supported operators.
        populated_params: dict[str, Any] = {"limit": view.limit}
        for flt in view.filters:
            assert flt.operator in SUPPORTED_FILTER_OPS
            assert flt.field in param_props, (
                f"view {view.title!r} filter {flt.field!r} not declared on {req.request_code}"
            )
            populated_params[flt.field] = _sample_param_value(param_props[flt.field])

        # Request params_model accepts default limit, bounds 1..500, and populated filters.
        assert req.params_model(limit=view.limit).limit == view.limit  # type: ignore[attr-defined]
        assert req.params_model(limit=1).limit == 1  # type: ignore[attr-defined]
        assert req.params_model(limit=500).limit == 500  # type: ignore[attr-defined]
        validated = req.params_model(**populated_params)
        assert validated.limit == view.limit  # type: ignore[attr-defined]

        for bad_limit in (0, -1, 501):
            with pytest.raises(ValidationError):
                req.params_model(limit=bad_limit)

        # Sort fields must exist on the row model.
        for sort_spec in view.sort:
            assert sort_spec.field in row_props, (
                f"view {view.title!r} sort field {sort_spec.field!r} missing from {req.request_code}"
            )

        # Chart views must name valid category and value fields.
        if view.visualization.type in {"bar", "line", "pie"}:
            assert view.visualization.category_field in row_props
            assert view.visualization.value_field in row_props


def test_seeded_views_never_expose_sensitive_or_restricted_fields() -> None:
    forbidden = {
        "sample_name",
        "external_id",
        "year_born",
        "age",
        "bmi",
        "stage",
        "bam_path",
        "output_dir",
        "qc_metrics_path",
    }
    for view in OMICS_SAVED_VIEWS:
        col_fields = {c.field for c in view.columns}
        leaked = col_fields & forbidden
        assert not leaked, f"view {view.title!r} leaked sensitive/restricted/internal fields: {leaked}"


def test_seeded_dashboards_reference_seeded_views_and_valid_grid() -> None:
    views_by_title = {v.title: v for v in OMICS_SAVED_VIEWS}
    assert len(OMICS_DASHBOARDS) >= 1

    for dashboard in OMICS_DASHBOARDS:
        assert dashboard.visibility == "scope"
        assert len(dashboard.widgets) >= 4
        used_views: set[str] = set()
        for widget in dashboard.widgets:
            assert widget.view_title in views_by_title, (
                f"dashboard {dashboard.title!r} references unknown view {widget.view_title!r}"
            )
            assert widget.view_title not in used_views, (
                f"dashboard {dashboard.title!r} duplicates view {widget.view_title!r}"
            )
            used_views.add(widget.view_title)
            assert 0 <= widget.grid_x < 12
            assert 2 <= widget.grid_w <= 12
            assert widget.grid_x + widget.grid_w <= 12
            assert widget.grid_y >= 0
            assert widget.grid_h >= 1
            assert widget.column_span in (1, 2)
            if widget.viz_override is not None:
                assert widget.viz_override.type in SUPPORTED_VIZ_TYPES


def test_seed_views_and_dashboards_is_noop_without_scopes() -> None:
    executed: list[str] = []

    class _MockCursor:
        def __init__(self) -> None:
            self._last: Any = None

        def execute(self, sql: str, params: tuple = ()) -> None:
            executed.append(" ".join(sql.split()))
            if "to_regclass" in sql:
                self._last = (True,)
            elif 'FROM "RBAC"."Scopes"' in sql:
                self._last = []
            else:
                self._last = None

        def fetchone(self) -> Any:
            return self._last if not isinstance(self._last, list) else None

        def fetchall(self) -> list[Any]:
            return self._last if isinstance(self._last, list) else []

    seeded = seed_views_and_dashboards(_MockCursor())
    assert seeded == 0
    assert not any("INSERT INTO" in sql for sql in executed)


# ---------------------------------------------------------------------------
# PostgreSQL integration tests
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def views_pg_env() -> dict[str, str]:
    if not which("psql"):
        pytest.skip("psql not installed")
    app_sql = _app_sql_dir()
    if app_sql is None:
        pytest.skip("GoliathApp sql_pg not found")
    assert app_sql is not None
    apply_sh = app_sql / "apply_schema.sh"
    nav_seed = app_sql / "seed_platform_nav_tree.sql"
    if not apply_sh.is_file() or not nav_seed.is_file():
        pytest.skip("GoliathApp apply_schema.sh or seed_platform_nav_tree.sql missing")

    admin = _pg_env("postgres")
    try:
        _psql("SELECT 1", admin)
    except RuntimeError:
        pytest.skip("PostgreSQL not reachable")

    _psql(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)', admin)
    _psql(f'CREATE DATABASE "{TEST_DB}"', admin)
    env = _pg_env(TEST_DB)

    subprocess.run(["bash", str(apply_sh)], env=env, check=True, cwd=str(app_sql))

    email = f"views-admin-{uuid.uuid4().hex[:8]}@test"
    user_id = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Users" ("FullName", email, "Active")
            VALUES ('Views Test Admin', '{email}', 1) RETURNING "ID"
            """,
            env,
        )
    )
    org_row = _psql(f"SELECT * FROM portal.sp_organization_create('ViewsTestOrg-{user_id}')", env)
    org_id = int(org_row.split("|")[0])
    scope_id = int(org_row.split("|")[1])
    _psql(f"SELECT grant_id FROM portal.sp_organization_set_admin({org_id}, {user_id})", env)
    subprocess.run(["psql", "-q", "-v", "ON_ERROR_STOP=1", "-f", str(nav_seed)], env=env, check=True)
    subprocess.run(["bash", str(DOMAIN_APPLY)], env=env, check=True, cwd=str(REPO_ROOT))

    with psycopg.connect(
        host=env["PGHOST"],
        port=env["PGPORT"],
        dbname=env["PGDATABASE"],
        user=env["PGUSER"],
        password=env["PGPASSWORD"],
    ) as conn:
        seed_omics_meta_classes(conn)
        seed_omics_semantic(conn)

    role_id = int(
        _psql(
            """SELECT "ID" FROM "RBAC"."Roles" WHERE "Name" = 'organization_admin' LIMIT 1""",
            env,
        )
    )
    token = f"views_tok_{uuid.uuid4().hex}"
    session_id = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Sessions" ("UserID", "ActiveScopeID", "Created")
            VALUES ({user_id}, {scope_id}, now())
            RETURNING "ID"
            """,
            env,
        )
    )
    _psql(
        f"""
        INSERT INTO "RBAC"."SessionTokens" ("SessionID", "TokenHash", "ExpiresAtUtc", "LastRefreshedAtUtc")
        VALUES ({session_id}, wf.wf_sha256_text('{token}'), now() + interval '1 hour', now())
        """,
        env,
    )
    _psql(f"SELECT * FROM portal.sp_session_set_active_role('{token}', {role_id})", env)
    env["VIEWS_SESSION_TOKEN"] = token
    env["VIEWS_ORG_ID"] = str(org_id)
    env["VIEWS_SCOPE_ID"] = str(scope_id)
    return env


def test_pg_seed_views_and_dashboard_idempotent(views_pg_env: dict[str, str]) -> None:
    def _snapshot() -> dict[str, Any]:
        views = _psql(
            """
            SELECT v.id, v.title, v.semantic_request_code, m.meta_obj_id
            FROM portal.operator_view v
            JOIN portal.operator_view_meta_map m ON m.legacy_view_id = v.id
            WHERE v.scope_id = """
            + views_pg_env["VIEWS_SCOPE_ID"]
            + " ORDER BY v.id",
            views_pg_env,
        )
        dashboards = _psql(
            """
            SELECT d.id, d.title, m.meta_obj_id
            FROM portal.operator_dashboard d
            JOIN portal.operator_dashboard_meta_map m ON m.legacy_dashboard_id = d.id
            WHERE d.scope_id = """
            + views_pg_env["VIEWS_SCOPE_ID"]
            + " ORDER BY d.id",
            views_pg_env,
        )
        widgets = _psql(
            """
            SELECT w.dashboard_id, w.view_id, w.widget_title, w.grid_x, w.grid_y, w.grid_w, w.grid_h
            FROM portal.operator_dashboard_widget w
            JOIN portal.operator_dashboard d ON d.id = w.dashboard_id
            WHERE d.scope_id = """
            + views_pg_env["VIEWS_SCOPE_ID"]
            + " ORDER BY w.sort_order, w.view_id",
            views_pg_env,
        )
        return {"views": views, "dashboards": dashboards, "widgets": widgets}

    before = _snapshot()
    assert len(before["views"].splitlines()) == len(OMICS_SAVED_VIEWS)
    assert len(before["dashboards"].splitlines()) == len(OMICS_DASHBOARDS)
    assert len(before["widgets"].splitlines()) == sum(len(d.widgets) for d in OMICS_DASHBOARDS)

    # Re-run the full semantic_catalog seed and assert zero duplicates and identical IDs.
    with psycopg.connect(
        host=views_pg_env["PGHOST"],
        port=views_pg_env["PGPORT"],
        dbname=views_pg_env["PGDATABASE"],
        user=views_pg_env["PGUSER"],
        password=views_pg_env["PGPASSWORD"],
    ) as conn:
        seed_omics_semantic(conn)

    after = _snapshot()
    assert after == before


def test_pg_session_lists_seeded_views_and_dashboard_with_meta_objects(
    views_pg_env: dict[str, str],
) -> None:
    token = views_pg_env["VIEWS_SESSION_TOKEN"]
    listed_views = _psql(
        f"""
        SELECT title, semantic_request_code, visibility, (meta_obj_id IS NOT NULL)::text
        FROM portal.sp_session_list_operator_views('{token}')
        ORDER BY title
        """,
        views_pg_env,
    )
    rows = [line.split("|") for line in listed_views.splitlines() if line]
    by_title = {r[0]: r for r in rows}
    for view in OMICS_SAVED_VIEWS:
        assert view.title in by_title, f"missing seeded view {view.title!r}"
        assert by_title[view.title][1] == view.semantic_request_code
        assert by_title[view.title][2] == view.visibility
        assert by_title[view.title][3] == "true"

    listed_dash = _psql(
        f"""
        SELECT dashboard_id, title, visibility, widget_count, (meta_obj_id IS NOT NULL)::text
        FROM portal.sp_session_list_operator_dashboards('{token}')
        WHERE title = 'Omics operations'
        """,
        views_pg_env,
    )
    parts = listed_dash.split("|")
    assert len(parts) == 5
    dashboard_id = int(parts[0])
    assert parts[1] == "Omics operations"
    assert parts[2] == "scope"
    assert int(parts[3]) == 4
    assert parts[4] == "true"

    widget_titles = _psql(
        f"""
        SELECT widget_title
        FROM portal.sp_session_list_dashboard_widgets('{token}', {dashboard_id})
        ORDER BY sort_order
        """,
        views_pg_env,
    ).splitlines()
    assert widget_titles == [
        "Studies by state",
        "Runs per study",
        "Recent sequencing runs",
        "Recent alignment results by engine",
    ]


def test_pg_each_seeded_view_request_accepts_declared_params_and_bounded_limit(
    views_pg_env: dict[str, str],
) -> None:
    token = views_pg_env["VIEWS_SESSION_TOKEN"]
    org_id = int(views_pg_env["VIEWS_ORG_ID"])
    req_by_code = {req.request_code: req for req in SEMANTIC_REQUESTS}

    for view in OMICS_SAVED_VIEWS:
        req = req_by_code[view.semantic_request_code]
        param_props = req.params_model.model_json_schema(mode="serialization").get(
            "properties", {}
        )

        # 1. Default view limit and boundary limits 1 and 500.
        for lim in (1, view.limit, 500):
            payload = json.dumps({"limit": lim})
            _psql(
                f"""
                SELECT count(*)
                FROM portal.sp_run_semantic_request(
                  '{token}', '{view.semantic_request_code}', '1', '{payload}'::jsonb
                )
                """,
                views_pg_env,
            )

        # 2. All declared filter parameters populated with valid typed values + limit.
        full_params: dict[str, Any] = {"limit": view.limit}
        for flt in view.filters:
            full_params[flt.field] = _sample_param_value(param_props[flt.field], org_id=org_id)
        full_payload = json.dumps(full_params)
        _psql(
            f"""
            SELECT count(*)
            FROM portal.sp_run_semantic_request(
              '{token}', '{view.semantic_request_code}', '1', '{full_payload}'::jsonb
            )
            """,
            views_pg_env,
        )

        # 3. Out-of-range limits must be rejected with GS400 limit validation.
        for bad_limit in (0, 501):
            bad_payload = json.dumps({"limit": bad_limit})
            with pytest.raises(RuntimeError, match="param limit must be integer between 1 and 500"):
                _psql(
                    f"""
                    SELECT count(*)
                    FROM portal.sp_run_semantic_request(
                      '{token}', '{view.semantic_request_code}', '1', '{bad_payload}'::jsonb
                    )
                    """,
                    views_pg_env,
                )
