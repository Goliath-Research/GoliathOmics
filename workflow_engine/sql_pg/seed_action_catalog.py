#!/usr/bin/env python3
"""Seed wf.workflow_action + wf.workflow_action_schema from goliath_app catalogs."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
REPO_ROOT = Path(__file__).resolve().parents[2]
WORKERS = REPO_ROOT / "workers"
WF_ENGINE = REPO_ROOT / "workflow_engine"

if str(WORKERS) not in sys.path:
    sys.path.insert(0, str(WORKERS))
if str(WF_ENGINE) not in sys.path:
    sys.path.insert(0, str(WF_ENGINE))

from goliath_app.actions.registry import load_action_catalog
from goliath_app.actions.schema_export import export_action_schemas
ALLOWED_PG_SSLMODES = frozenset({"verify-full", "verify-ca"})
DEFAULT_CA_BUNDLE = Path("/etc/ssl/certs/ca-certificates.crt")


def resolve_pg_sslmode(raw: str | None = None) -> str:
    mode = (os.environ.get("PGSSLMODE", "") if raw is None else raw).strip().lower() or "verify-full"
    if mode not in ALLOWED_PG_SSLMODES:
        raise ValueError(
            f"Refusing weak or unsupported PGSSLMODE={mode!r}; must be 'verify-full' or 'verify-ca'"
        )
    return mode


def resolve_pg_sslrootcert(raw: str | None = None) -> str | None:
    cert = (os.environ.get("PGSSLROOTCERT", "") if raw is None else raw).strip()
    if cert:
        return cert
    if DEFAULT_CA_BUNDLE.is_file():
        return str(DEFAULT_CA_BUNDLE)
    return None


def _connect():
    import psycopg

    try:
        sslmode = resolve_pg_sslmode()
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    kwargs = dict(
        host=os.environ["PGHOST"],
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ["PGDATABASE"],
        user=os.environ["PGUSER"],
        sslmode=sslmode,
    )
    sslrootcert = resolve_pg_sslrootcert()
    if sslrootcert:
        kwargs["sslrootcert"] = sslrootcert
    password = os.environ.get("PGPASSWORD")
    if password:
        kwargs["password"] = password
    return psycopg.connect(**kwargs)


def _upsert_runtime_metadata(cur, entry) -> None:
    """Upsert CLI/dispatch metadata for one omics runtime catalog row."""
    dispatch = entry.dispatch.to_dict() if entry.dispatch else {}
    argv_map = {k: v for k, v in entry.argv_map} if entry.argv_map else None
    max_per_worker = dispatch.get("max_per_worker")
    affinity_key_field = dispatch.get("affinity_key_field")
    cur.execute(
        """
        CALL wf.wf_repo_upsert_workflow_action(
          %s, %s, %s, %s, %s, %s, %s::jsonb,
          %s, %s, %s, %s, %s, %s
        )
        """,
        (
            entry.action_name,
            entry.capability,
            entry.schema_id,
            entry.execution_mode,
            entry.cli_tool,
            entry.resolved_in_process_handler(),
            json.dumps(argv_map) if argv_map else None,
            int(max_per_worker) if max_per_worker is not None else None,
            bool(dispatch.get("exclusive_worker", False)),
            str(affinity_key_field) if affinity_key_field else None,
            bool(dispatch.get("prefer_previous_worker", False)),
            bool(dispatch.get("prefer_continue_group", False)),
            bool(dispatch.get("require_previous_worker", False)),
        ),
    )


def compile_profile_args(spec) -> tuple:
    """How the platform DomainProgram compiler lowers this action (wf.action_compile_profile)."""
    effects = getattr(spec, "domain_effects", None)
    effects_doc = asdict(effects) if effects is not None else None
    return (
        spec.action_name,
        getattr(spec, "tool", None) or spec.action_name,
        getattr(spec, "action_config_key", None),
        list(getattr(spec, "context_vars", None) or ()),
        json.dumps(effects_doc) if effects_doc is not None else None,
    )


def _has_compile_profiles(cur) -> bool:
    cur.execute(
        "SELECT to_regprocedure("
        "'wf.wf_repo_upsert_action_compile_profile(text,text,text,text[],jsonb)') IS NOT NULL"
    )
    row = cur.fetchone()
    return bool(row and row[0])


def seed_semantic(conn) -> int:
    count = 0
    with conn.cursor() as cur:
        has_profiles = _has_compile_profiles(cur)
        for spec in load_action_catalog():
            cur.execute(
                """
                CALL wf.wf_repo_upsert_semantic_action(
                  %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                """,
                (
                    spec.action_name,
                    spec.resolved_capability,
                    spec.namespace,
                    spec.level.value,
                    spec.resolved_exposure.value,
                    spec.display_name,
                    spec.schema_version,
                    spec.overrides,
                    None,
                    "in_process" if spec.in_process_handler else "cli",
                    spec.in_process_handler,
                ),
            )
            for row in export_action_schemas(spec):
                cur.execute(
                    """
                    CALL wf.wf_repo_upsert_action_schema(
                      %s, %s, %s::jsonb, %s, %s, %s
                    )
                    """,
                    (
                        row.action_name,
                        row.direction,
                        json.dumps(row.schema_json),
                        row.schema_id,
                        row.schema_version,
                        row.content_hash,
                    ),
                )
            if has_profiles:
                cur.execute(
                    "SELECT wf.wf_repo_upsert_action_compile_profile(%s, %s, %s, %s, %s::jsonb)",
                    compile_profile_args(spec),
                )
            count += 1
    return count


def seed_omics_runtime(conn) -> int:
    from methyl_worker.action_runtime import RUNTIME_CATALOG

    count = 0
    with conn.cursor() as cur:
        for entry in RUNTIME_CATALOG:
            _upsert_runtime_metadata(cur, entry)
            count += 1
    return count


def seed(conn) -> tuple[int, int]:
    semantic = seed_semantic(conn)
    runtime = seed_omics_runtime(conn)
    conn.commit()
    return semantic, runtime


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--use-db", action="store_true", help="Apply rows via libpq")
    parser.add_argument("--dry-run", action="store_true", help="Print actions only")
    args = parser.parse_args()

    catalog = load_action_catalog()
    if args.dry_run or not args.use_db:
        for spec in catalog:
            print(spec.action_name, spec.namespace, spec.level.value)
        return 0

    for key in ("PGHOST", "PGDATABASE", "PGUSER"):
        if not os.environ.get(key):
            print(f"missing required env {key}", file=sys.stderr)
            return 2

    with _connect() as conn:
        semantic, runtime = seed(conn)
    print(f"seeded {semantic} semantic action(s), {runtime} runtime metadata row(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
