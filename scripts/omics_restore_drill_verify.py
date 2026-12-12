"""HIPAA O20: GoliathOmics backup/restore drill verification runner.

Follows GoliathApp's ``docs/security/backup-and-restore-runbook.md`` (W19):
  1. Applies GoliathApp platform schema & seeds (steps 1-4).
  2. Applies GoliathOmics domain schema & seeds in official order (step 5).
  3. Replays ``portal.sp_replay_shred_ledger()`` so subjects erased under O19
     stay permanently unreadable even if a backup predated the erasure.
  4. Verifies ``portal.fn_ledger_verify_all()`` returns 0 failure rows and
     ``portal.sp_security_meta_verify_production()`` succeeds.
  5. Records a ``platform/RestoreDrill`` Meta object via
     ``portal.sp_session_restore_drill_record``.

SAFETY RULE: Never run against live production or the legacy read-only
``GoliathOmics`` database. Only clean scratch databases or disposable Neon
backup branches are permitted.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_DB_NAMES: frozenset[str] = frozenset(
    {
        "goliathomics",
        "goliath_omics",
        "goliath_prod",
        "goliath",
        "prod",
        "production",
        "main",
        "postgres",
    }
)

SCRATCH_DB_NAME_RE = re.compile(r"(drill|scratch|restore|test|ci|branch)", re.IGNORECASE)


def validate_scratch_database_name(db_name: str) -> str:
    """Refuse production and legacy read-only ``GoliathOmics`` database names."""
    cleaned = (db_name or "").strip()
    if not cleaned:
        raise ValueError("restore_drill_database_name_required")
    lowered = cleaned.lower()
    if lowered in FORBIDDEN_DB_NAMES:
        raise ValueError(
            f"restore_drill_refused_protected_database: '{cleaned}' is forbidden; "
            "restore drills must target a clean scratch database or disposable Neon branch"
        )
    if not SCRATCH_DB_NAME_RE.search(cleaned):
        raise ValueError(
            f"restore_drill_requires_scratch_db_name: '{cleaned}' does not match "
            "a scratch/drill/restore/test/branch naming pattern"
        )
    return cleaned


@dataclass(frozen=True)
class OmicsRestoreDrillReport:
    performed_at_utc: str
    database_name: str
    measured_rto_seconds: int
    measured_rpo_seconds: int
    shred_keys_replayed: int
    ledger_problems: int
    checkpoint_count: int
    security_meta_verified: bool
    drill_obj_id: int | None
    passed: bool


def evaluate_omics_restore_checks(
    *,
    database_name: str,
    elapsed_seconds: float,
    measured_rpo_seconds: int,
    shred_keys_replayed: int,
    ledger_problems: Sequence[Any],
    checkpoint_rows: Sequence[Any],
    security_meta_verified: bool,
    drill_obj_id: int | None = None,
) -> OmicsRestoreDrillReport:
    problems_count = len(ledger_problems)
    checkpoints_count = len(checkpoint_rows)
    passed = problems_count == 0 and checkpoints_count > 0 and security_meta_verified
    return OmicsRestoreDrillReport(
        performed_at_utc=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        database_name=database_name,
        measured_rto_seconds=max(0, int(round(elapsed_seconds))),
        measured_rpo_seconds=max(0, int(measured_rpo_seconds)),
        shred_keys_replayed=max(0, int(shred_keys_replayed)),
        ledger_problems=problems_count,
        checkpoint_count=checkpoints_count,
        security_meta_verified=security_meta_verified,
        drill_obj_id=drill_obj_id,
        passed=passed,
    )


def build_official_apply_steps(goliathapp_sql_dir: Path) -> list[tuple[list[str], Path]]:
    """Return the official GoliathApp (steps 1-4) + GoliathOmics (step 5) apply/seed commands."""
    steps: list[tuple[list[str], Path]] = [
        (["bash", str(goliathapp_sql_dir / "apply_schema.sh")], goliathapp_sql_dir),
    ]
    nav_sql = goliathapp_sql_dir / "seed_platform_nav_tree.sql"
    if nav_sql.is_file():
        steps.append((["psql", "-q", "-v", "ON_ERROR_STOP=1", "-f", str(nav_sql)], goliathapp_sql_dir))

    steps.extend(
        [
            (["bash", str(REPO_ROOT / "scripts" / "apply_domain_schema.sh")], REPO_ROOT),
            ([sys.executable, "-m", "goliath_omics.seed.meta_classes"], REPO_ROOT),
            ([sys.executable, "-m", "goliath_omics.seed.semantic_catalog"], REPO_ROOT),
        ]
    )
    return steps


def _psql_scalar(env: Mapping[str, str], sql: str) -> str:
    proc = subprocess.run(
        ["psql", "-q", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", sql],
        env=dict(env),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _sql_lit(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def run_omics_restore_drill(
    *,
    env: Mapping[str, str] | None = None,
    goliathapp_sql_dir: Path | None = None,
    session_token: str | None = None,
    drill_label: str = "Omics O20 restore drill",
    measured_rpo_seconds: int = 0,
    target_rto_seconds: int | None = 3600,
    target_rpo_seconds: int | None = 300,
    findings: str | None = None,
    skip_apply: bool = False,
    dry_run: bool = False,
) -> OmicsRestoreDrillReport:
    """Execute or dry-run the O20 Omics restore drill against a scratch database."""
    effective_env = dict(os.environ if env is None else env)
    db_name = effective_env.get("PGDATABASE", "omics_restore_drill_scratch")

    if dry_run:
        safe_db = validate_scratch_database_name(db_name)
        return evaluate_omics_restore_checks(
            database_name=safe_db,
            elapsed_seconds=0.0,
            measured_rpo_seconds=measured_rpo_seconds,
            shred_keys_replayed=0,
            ledger_problems=[],
            checkpoint_rows=[{"ledger_name": "omics_clinical.record_history", "last_seq": 0}],
            security_meta_verified=True,
            drill_obj_id=None,
        )

    safe_db = validate_scratch_database_name(db_name)
    effective_env.setdefault("PYTHONPATH", str(REPO_ROOT / "src"))
    if str(REPO_ROOT / "src") not in effective_env["PYTHONPATH"].split(os.pathsep):
        effective_env["PYTHONPATH"] = f"{REPO_ROOT / 'src'}{os.pathsep}{effective_env['PYTHONPATH']}"

    start = time.monotonic()

    if not skip_apply:
        app_sql = goliathapp_sql_dir or Path(
            effective_env.get("GOLIATH_APP_SQL_DIR", str(REPO_ROOT / "_goliathapp" / "workflow_engine" / "sql_pg"))
        )
        if not (app_sql / "apply_schema.sh").is_file():
            raise FileNotFoundError(f"GoliathApp apply_schema.sh not found under {app_sql}")
        for cmd, cwd in build_official_apply_steps(app_sql):
            subprocess.run(cmd, env=effective_env, cwd=str(cwd), check=True)

    # Step 7 (GoliathApp W19 runbook): replay shred ledger, verify all ledgers, verify security Meta.
    shred_raw = _psql_scalar(effective_env, "SELECT portal.sp_replay_shred_ledger()")
    shred_count = int(shred_raw or "0")

    problems_raw = _psql_scalar(
        effective_env,
        "SELECT COALESCE(json_agg(row_to_json(t)), '[]'::json) FROM portal.fn_ledger_verify_all() t",
    )
    problems = json.loads(problems_raw) if problems_raw else []

    checkpoint_raw = _psql_scalar(
        effective_env,
        "SELECT COALESCE(json_agg(row_to_json(t)), '[]'::json) FROM portal.fn_ledger_checkpoint() t",
    )
    checkpoints = json.loads(checkpoint_raw) if checkpoint_raw else []

    _psql_scalar(effective_env, "SELECT portal.sp_security_meta_verify_production()")
    elapsed = time.monotonic() - start

    passed_pre = len(problems) == 0 and len(checkpoints) > 0
    drill_obj_id: int | None = None
    if session_token:
        target_rto_sql = "NULL" if target_rto_seconds is None else str(int(target_rto_seconds))
        target_rpo_sql = "NULL" if target_rpo_seconds is None else str(int(target_rpo_seconds))
        findings_sql = "NULL" if not findings else _sql_lit(findings)
        result_str = "PASSED" if passed_pre else "FAILED"
        rec_raw = _psql_scalar(
            effective_env,
            f"""
            SELECT drill_obj_id
            FROM portal.sp_session_restore_drill_record(
              {_sql_lit(session_token)},
              {_sql_lit(drill_label)},
              now() - ({max(0, int(measured_rpo_seconds))} || ' seconds')::interval,
              {max(0, int(round(elapsed)))},
              {max(0, int(measured_rpo_seconds))},
              {_sql_lit(result_str)},
              {'true' if len(problems) == 0 else 'false'},
              true,
              true,
              {shred_count},
              {target_rto_sql},
              {target_rpo_sql},
              {findings_sql}
            )
            """,
        )
        drill_obj_id = int(rec_raw)

    return evaluate_omics_restore_checks(
        database_name=safe_db,
        elapsed_seconds=elapsed,
        measured_rpo_seconds=measured_rpo_seconds,
        shred_keys_replayed=shred_count,
        ledger_problems=problems,
        checkpoint_rows=checkpoints,
        security_meta_verified=True,
        drill_obj_id=drill_obj_id,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify official GoliathOmics O20 restore drill steps on a clean scratch database."
    )
    parser.add_argument("--dry-run", action="store_true", help="Validate target name and emit synthetic report.")
    parser.add_argument("--skip-apply", action="store_true", help="Skip schema apply/seed steps on already-restored scratch DB.")
    parser.add_argument("--goliathapp-sql-dir", type=Path, default=None, help="Path to GoliathApp workflow_engine/sql_pg.")
    parser.add_argument("--drill-label", default="Omics O20 restore drill", help="Label for platform/RestoreDrill.")
    parser.add_argument("--measured-rpo-seconds", type=int, default=0)
    parser.add_argument("--output-json", type=Path, default=None)
    args = parser.parse_args(argv)

    report = run_omics_restore_drill(
        goliathapp_sql_dir=args.goliathapp_sql_dir,
        session_token=os.environ.get("GOLIATH_RESTORE_DRILL_SESSION_TOKEN"),
        drill_label=args.drill_label,
        measured_rpo_seconds=args.measured_rpo_seconds,
        skip_apply=args.skip_apply,
        dry_run=args.dry_run,
    )
    payload = json.dumps(asdict(report), indent=2, sort_keys=True)
    if args.output_json is not None:
        args.output_json.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
