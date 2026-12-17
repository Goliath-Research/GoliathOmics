"""HIPAA Phase D PostgreSQL and contract tests for O17 (omics/RemoteAdminSession)."""

from __future__ import annotations

import os
import subprocess
import uuid
from pathlib import Path
from shutil import which

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
LEGACY_SQL_DIR = REPO_ROOT / "workflow_engine" / "sql_pg"
SCHEMA_FILE = REPO_ROOT / "database" / "schema" / "30_omics_remote_admin_session.sql"


def _safe_tag() -> str:
    # Avoid 6+ consecutive decimal digits (O22 reject_mrn_digit_run).
    return f"RA{uuid.uuid4().hex[:3]}Z{uuid.uuid4().hex[:3]}".upper()


def _sql_lit(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def test_o17_schema_file_registered_and_symlinked() -> None:
    assert SCHEMA_FILE.is_file()
    symlink = LEGACY_SQL_DIR / "omics_remote_admin_session.sql"
    assert symlink.is_symlink()
    assert symlink.resolve() == SCHEMA_FILE.resolve()

    order_text = (REPO_ROOT / "scripts" / "domain_schema_order.sh").read_text(encoding="utf-8")
    assert "30_omics_remote_admin_session.sql" in order_text
    assert "omics_remote_admin_session.sql" in order_text

    apply_text = (LEGACY_SQL_DIR / "apply_schema.sh").read_text(encoding="utf-8")
    assert "omics_remote_admin_session.sql" in apply_text

    sql_text = SCHEMA_FILE.read_text(encoding="utf-8")
    assert "omics/RemoteAdminSession" in sql_text
    assert "RequiresStepUp" in sql_text
    assert "'sql'" in sql_text
    for method in ("Request", "Approve", "Close", "Review", "ExpireDue"):
        assert f"'{method}'" in sql_text
    for scope in ("restart_service", "read_service_logs", "upgrade_release", "diagnose"):
        assert f"'{scope}'" in sql_text
    assert "partner_storage_read_allowed = false" in sql_text


@pytest.fixture(scope="module")
def pg_o17_env():
    if not which("psql"):
        pytest.skip("psql not installed")
    app_sql = Path(
        os.environ.get(
            "GOLIATH_APP_SQL_DIR",
            REPO_ROOT / "_goliathapp" / "workflow_engine" / "sql_pg",
        )
    )
    omics_apply = LEGACY_SQL_DIR / "apply_schema.sh"
    if not (app_sql / "apply_schema.sh").is_file() or not omics_apply.is_file():
        pytest.skip("schema apply scripts missing")
    env = os.environ.copy()
    env.setdefault("PGHOST", os.environ.get("POSTGRES_HOST", "localhost"))
    env.setdefault("PGPORT", os.environ.get("POSTGRES_PORT", "5432"))
    env.setdefault("PGUSER", os.environ.get("POSTGRES_USER", "postgres"))
    env.setdefault("PGDATABASE", os.environ.get("POSTGRES_DB", "goliath_omics_phase_d_test"))
    if env.get("POSTGRES_PASSWORD"):
        env["PGPASSWORD"] = env["POSTGRES_PASSWORD"]
    env.setdefault("PGPASSWORD", os.environ.get("PGPASSWORD", "methyl"))
    proc = subprocess.run(
        ["psql", "-q", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", "SELECT 1"],
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        pytest.skip("PostgreSQL not reachable")
    subprocess.run(["bash", str(app_sql / "apply_schema.sh")], env=env, check=True, cwd=str(app_sql))
    subprocess.run(["bash", str(omics_apply)], env=env, check=True, cwd=str(omics_apply.parent))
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


def _create_user_and_session(
    env: dict[str, str],
    *,
    tag: str,
    scope_id: int,
    role_name: str | None = None,
    stale_auth: bool = False,
) -> tuple[int, str]:
    email = f"{tag.lower()}@example.test"
    uid = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Users" (email, "FullName", "Active")
            VALUES ({_sql_lit(email)}, {_sql_lit(tag)}, 1)
            RETURNING "ID"
            """,
            env,
        )
    )
    if role_name is not None:
        _psql(
            f"""
            INSERT INTO "RBAC"."UserRoleGrants" ("UserID", "RoleID", "GrantType", "ScopeID", "Active", "GrantedAtUtc")
            SELECT {uid}, r."ID", 'DIRECT', {scope_id}, true, now()
            FROM "RBAC"."Roles" r
            WHERE r."Name" = {_sql_lit(role_name)}
            """,
            env,
        )
    token = f"tok-{tag}-{uuid.uuid4().hex[:8]}"
    auth_expr = "now() - interval '2 hours'" if stale_auth else "now()"
    sess_id = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Sessions" (
              "UserID", "Created", "ActiveScopeID", "AuthenticatedAtUtc", "MfaVerified"
            )
            VALUES (
              {uid},
              now(),
              {scope_id},
              {auth_expr},
              {'false' if stale_auth else 'true'}
            )
            RETURNING "ID"
            """,
            env,
        )
    )
    _psql(
        f"""
        INSERT INTO "RBAC"."SessionTokens" (
          "SessionID", "TokenHash", "ExpiresAtUtc", "LastRefreshedAtUtc"
        )
        VALUES (
          {sess_id},
          wf.wf_sha256_text({_sql_lit(token)}),
          now() + interval '8 hours',
          now()
        )
        """,
        env,
    )
    return uid, token


def test_pg_o17_meta_class_and_methods_registered(pg_o17_env: dict[str, str]) -> None:
    env = pg_o17_env
    audit_reads = _psql(
        """SELECT "AuditReads" FROM "Meta"."Classes" WHERE "Name" = 'omics/RemoteAdminSession'""",
        env,
    )
    assert audit_reads == "t"

    methods = _psql(
        """
        SELECT m."Name" || ':' || m."ImplKind" || ':' || m."RequiresStepUp"::text
        FROM "Meta"."Methods" m
        JOIN "Meta"."Classes" c ON c."ID" = m."ClassID"
        WHERE c."Name" = 'omics/RemoteAdminSession'
        ORDER BY m."Name"
        """,
        env,
    ).splitlines()
    assert methods == [
        "Approve:sql:false",
        "Close:sql:false",
        "ExpireDue:sql:false",
        "Request:sql:true",
        "Review:sql:false",
    ]


def test_pg_o17_step_up_partner_approval_self_approval_close_review_and_expiry(
    pg_o17_env: dict[str, str],
) -> None:
    env = pg_o17_env
    tag = _safe_tag()

    org_row = _psql(f"SELECT * FROM portal.sp_organization_create({_sql_lit('Org-' + tag)})", env)
    _org_id, scope_id_str = org_row.split("|")
    scope_id = int(scope_id_str)

    site_id = int(
        _psql(
            f"""
            INSERT INTO portal."Institutions" ("Name")
            VALUES ({_sql_lit('PartnerSite-' + tag)})
            RETURNING "ID"
            """,
            env,
        )
    )

    # 1. Operator with stale authentication (fails step-up GS428 on Request).
    op_uid, op_stale_tok = _create_user_and_session(
        env, tag=f"op-{tag}", scope_id=scope_id, role_name=None, stale_auth=True
    )
    with pytest.raises(RuntimeError, match="step_up_required"):
        _psql(
            f"""
            SELECT * FROM omics_clinical.sp_remote_admin_session_request(
              {_sql_lit(op_stale_tok)}, {site_id}, 'goliath.jdoe',
              'Restart stalled methyl-worker systemd unit after kernel patch',
              'restart_service', 1800
            )
            """,
            env,
        )

    # 2. Record MFA step-up -> Request succeeds as REQUESTED (never ACTIVE without partner approval).
    _psql(
        f"""
        SELECT * FROM portal.sp_session_record_step_up(
          {_sql_lit(op_stale_tok)}, ARRAY['mfa'], 'urn:mfa', now()
        )
        """,
        env,
    )

    # Shared account names are rejected.
    with pytest.raises(RuntimeError, match="partner-issued named account"):
        _psql(
            f"""
            SELECT * FROM omics_clinical.sp_remote_admin_session_request(
              {_sql_lit(op_stale_tok)}, {site_id}, 'root',
              'Restart stalled methyl-worker systemd unit after kernel patch',
              'restart_service', 1800
            )
            """,
            env,
        )

    req_row = _psql(
        f"""
        SELECT session_id, status
        FROM omics_clinical.sp_remote_admin_session_request(
          {_sql_lit(op_stale_tok)}, {site_id}, 'goliath.jdoe',
          'Restart stalled methyl-worker systemd unit after kernel patch',
          'restart_service', 1800
        )
        """,
        env,
    )
    sid_str, status = req_row.split("|")
    sid = int(sid_str)
    assert status == "REQUESTED"
    assert _psql(f"SELECT omics_clinical.fn_remote_admin_session_is_active({sid})", env) == "f"

    # 3. Non-partner user cannot approve.
    _other_uid, non_partner_tok = _create_user_and_session(
        env, tag=f"nonpartner-{tag}", scope_id=scope_id, role_name=None, stale_auth=False
    )
    with pytest.raises(RuntimeError, match="partner role required"):
        _psql(
            f"""
            SELECT * FROM omics_clinical.sp_remote_admin_session_approve(
              {_sql_lit(non_partner_tok)}, {sid}, 'partner.alice', 'rec-partner-01'
            )
            """,
            env,
        )

    # 4. Requesting operator CANNOT self-approve even if granted partner_site_admin.
    _psql(
        f"""
        INSERT INTO "RBAC"."UserRoleGrants" ("UserID", "RoleID", "GrantType", "ScopeID", "Active", "GrantedAtUtc")
        SELECT {op_uid}, r."ID", 'DIRECT', {scope_id}, true, now()
        FROM "RBAC"."Roles" r WHERE r."Name" = 'partner_site_admin'
        """,
        env,
    )
    with pytest.raises(RuntimeError, match="cannot approve their own"):
        _psql(
            f"""
            SELECT * FROM omics_clinical.sp_remote_admin_session_approve(
              {_sql_lit(op_stale_tok)}, {sid}, 'goliath.jdoe', 'rec-self'
            )
            """,
            env,
        )

    # 5. Distinct partner_site_admin approves -> ACTIVE.
    _partner_uid, partner_tok = _create_user_and_session(
        env, tag=f"partner-{tag}", scope_id=scope_id, role_name="partner_site_admin", stale_auth=False
    )
    app_row = _psql(
        f"""
        SELECT session_id, status
        FROM omics_clinical.sp_remote_admin_session_approve(
          {_sql_lit(partner_tok)}, {sid}, 'partner.alice', 'partner-rec://vault/sess-a'
        )
        """,
        env,
    )
    assert app_row == f"{sid}|ACTIVE"
    assert _psql(f"SELECT omics_clinical.fn_remote_admin_session_is_active({sid})", env) == "t"

    # 6. Close session + verify non-resumability + Review (non-self).
    closed = _psql(
        f"""
        SELECT omics_clinical.sp_remote_admin_session_close(
          {_sql_lit(op_stale_tok)}, {sid}, 'partner-rec://vault/sess-a-final'
        )
        """,
        env,
    )
    assert closed == "t"
    assert _psql(f"SELECT omics_clinical.fn_remote_admin_session_is_active({sid})", env) == "f"

    with pytest.raises(RuntimeError, match="not awaiting approval"):
        _psql(
            f"""
            SELECT * FROM omics_clinical.sp_remote_admin_session_approve(
              {_sql_lit(partner_tok)}, {sid}, 'partner.alice', NULL
            )
            """,
            env,
        )

    with pytest.raises(RuntimeError, match="closed remote admin session cannot be resumed"):
        _psql(f"UPDATE omics_clinical.remote_admin_session SET status = 'ACTIVE' WHERE id = {sid}", env)

    # Operator cannot self-review.
    with pytest.raises(RuntimeError, match="cannot review their own"):
        _psql(
            f"""
            SELECT omics_clinical.sp_remote_admin_session_review(
              {_sql_lit(op_stale_tok)}, {sid}, 'approved', NULL, 'self review attempt'
            )
            """,
            env,
        )

    # Partner reviews closed session.
    _psql(
        f"""
        SELECT omics_clinical.sp_remote_admin_session_review(
          {_sql_lit(partner_tok)}, {sid}, 'approved', 'partner-rec://vault/sess-a-final',
          'Verified service restart only; no storage access.'
        )
        """,
        env,
    )
    outcome = _psql(
        f"SELECT review_outcome FROM omics_clinical.remote_admin_session WHERE id = {sid}",
        env,
    )
    assert outcome == "approved"

    # 7. Expiry & non-resumability test on a second session.
    req2 = _psql(
        f"""
        SELECT session_id
        FROM omics_clinical.sp_remote_admin_session_request(
          {_sql_lit(op_stale_tok)}, {site_id}, 'goliath.jdoe',
          'Collect systemd journal logs for worker crash investigation',
          'read_service_logs', 600
        )
        """,
        env,
    )
    sid2 = int(req2)
    _psql(
        f"""
        SELECT * FROM omics_clinical.sp_remote_admin_session_approve(
          {_sql_lit(partner_tok)}, {sid2}, 'partner.alice', 'partner-rec://vault/sess-b'
        )
        """,
        env,
    )
    # Simulate time elapsed past expires_at_utc.
    _psql(
        f"""
        UPDATE omics_clinical.remote_admin_session
        SET starts_at_utc = now() - interval '2 hours',
            expires_at_utc = now() - interval '1 minute'
        WHERE id = {sid2}
        """,
        env,
    )
    # Immediately inactive even before ExpireDue runs.
    assert _psql(f"SELECT omics_clinical.fn_remote_admin_session_is_active({sid2})", env) == "f"

    expired_count = int(
        _psql(
            f"SELECT omics_clinical.sp_session_remote_admin_session_expire_due({_sql_lit(partner_tok)})",
            env,
        )
    )
    assert expired_count >= 1
    assert _psql(f"SELECT status FROM omics_clinical.remote_admin_session WHERE id = {sid2}", env) == "EXPIRED"

    # Expired session cannot be resumed via Approve, Close, or direct UPDATE.
    with pytest.raises(RuntimeError, match="expired remote admin session cannot be resumed"):
        _psql(
            f"""
            SELECT * FROM omics_clinical.sp_remote_admin_session_approve(
              {_sql_lit(partner_tok)}, {sid2}, 'partner.alice', NULL
            )
            """,
            env,
        )
    with pytest.raises(RuntimeError, match="expired remote admin session cannot be resumed"):
        _psql(f"UPDATE omics_clinical.remote_admin_session SET status = 'ACTIVE' WHERE id = {sid2}", env)

    # DB invariant: partner_storage_read_allowed can never be set true.
    with pytest.raises(RuntimeError, match="CK_omics_remote_admin_no_storage_read"):
        _psql(
            f"UPDATE omics_clinical.remote_admin_session SET partner_storage_read_allowed = true WHERE id = {sid2}",
            env,
        )

    # Event ledger recorded lifecycle events and is append-only.
    ev_kinds = _psql(
        f"SELECT string_agg(event_kind, ',' ORDER BY id) FROM omics_clinical.remote_admin_session_event WHERE session_id = {sid}",
        env,
    )
    assert ev_kinds == "requested,approved,closed,reviewed"
    with pytest.raises(RuntimeError):
        _psql(f"DELETE FROM omics_clinical.remote_admin_session_event WHERE session_id = {sid}", env)
