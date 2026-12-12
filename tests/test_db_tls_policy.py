"""O2 — Verified database TLS everywhere: per-script accepted/refused sslmode tests."""

from __future__ import annotations

import importlib.util
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WEAK_MODES = ("disable", "allow", "prefer", "require", "invalid")
ALLOWED_MODES = ("verify-full", "verify-ca")


def _load_script_module(rel_path: str, module_name: str):
    path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    ("rel_path", "mod_name"),
    [
        ("scripts/import_ena_public_samples.py", "o2_import_ena"),
        ("scripts/sync_cfg_profiles_and_action_catalog.py", "o2_sync_cfg"),
        ("workflow_engine/sql_pg/seed_action_catalog.py", "o2_seed_catalog"),
    ],
)
def test_python_db_scripts_enforce_verified_tls(
    rel_path: str,
    mod_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_script_module(rel_path, mod_name)

    monkeypatch.delenv("PGSSLMODE", raising=False)
    assert mod.resolve_pg_sslmode() == "verify-full"

    for allowed in ALLOWED_MODES:
        monkeypatch.setenv("PGSSLMODE", allowed)
        assert mod.resolve_pg_sslmode() == allowed

    for weak in WEAK_MODES:
        monkeypatch.setenv("PGSSLMODE", weak)
        with pytest.raises(ValueError, match="Refusing weak or unsupported PGSSLMODE"):
            mod.resolve_pg_sslmode()

    monkeypatch.setenv("PGSSLROOTCERT", "/custom/ca.pem")
    assert mod.resolve_pg_sslrootcert() == "/custom/ca.pem"


def _make_stub_psql(tmp_path: Path) -> tuple[Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log_path = tmp_path / "psql.log"
    psql = bin_dir / "psql"
    psql.write_text(
        f"#!/usr/bin/env bash\n"
        f"printf 'PGSSLMODE=%s PGSSLROOTCERT=%s\\n' \"${{PGSSLMODE:-}}\" \"${{PGSSLROOTCERT:-}}\" >> '{log_path}'\n"
        f"exit 0\n",
        encoding="utf-8",
    )
    psql.chmod(psql.stat().st_mode | stat.S_IXUSR)
    return bin_dir, log_path


@pytest.mark.parametrize("weak_mode", WEAK_MODES)
def test_apply_domain_schema_refuses_weak_sslmode(tmp_path: Path, weak_mode: str) -> None:
    bin_dir, _ = _make_stub_psql(tmp_path)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "PGHOST": "db.example",
        "PGDATABASE": "goliath",
        "PGUSER": "owner",
        "PGPASSWORD": "secret",
        "PGSSLMODE": weak_mode,
    }
    proc = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts/apply_domain_schema.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "Refusing weak or unsupported PGSSLMODE" in proc.stderr


def test_apply_domain_schema_defaults_to_verify_full(tmp_path: Path) -> None:
    bin_dir, log_path = _make_stub_psql(tmp_path)
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PGSSLMODE", "PGSSLROOTCERT")
    }
    env.update(
        {
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
            "PGHOST": "db.example",
            "PGDATABASE": "goliath",
            "PGUSER": "owner",
            "PGPASSWORD": "secret",
            "DOMAIN_SCHEMA_ONLY": "01_portal_clinical_schema.sql",
        }
    )
    proc = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts/apply_domain_schema.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    logged = log_path.read_text(encoding="utf-8")
    assert "PGSSLMODE=verify-full" in logged


@pytest.mark.parametrize("weak_mode", WEAK_MODES)
def test_deploy_process_pack_catalog_refuses_weak_sslmode(tmp_path: Path, weak_mode: str) -> None:
    bin_dir, _ = _make_stub_psql(tmp_path)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "PGHOST": "db.example",
        "PGDATABASE": "goliath",
        "PGUSER": "owner",
        "PGPASSWORD": "secret",
        "PGSSLMODE": weak_mode,
        "GOLIATH_ROLLOUTS_SKIP_SERVICES": "process-pack-catalog",
    }
    proc = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts/deploy_process_pack_catalog.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "Refusing weak or unsupported PGSSLMODE" in proc.stderr


@pytest.mark.parametrize("weak_mode", WEAK_MODES)
def test_deploy_test_bed_refuses_weak_sslmode(tmp_path: Path, weak_mode: str) -> None:
    bin_dir, _ = _make_stub_psql(tmp_path)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "PGHOST": "db-test.example",
        "PGDATABASE": "goliath_test",
        "PGUSER": "owner",
        "PGPASSWORD": "secret",
        "PGSSLMODE": weak_mode,
    }
    proc = subprocess.run(
        ["bash", str(REPO_ROOT / "workflow_engine/sql_pg/deploy_test_bed.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "Refusing weak or unsupported PGSSLMODE" in proc.stderr


@pytest.mark.parametrize("weak_mode", WEAK_MODES)
def test_deploy_target_refuses_weak_sslmode(weak_mode: str) -> None:
    target_name = f"tmp-weak-tls-{weak_mode}-{os.getpid()}"
    profile = REPO_ROOT / "deploy" / "targets" / f"{target_name}.json"
    profile.write_text(
        f"""{{
  "name": "{target_name}",
  "rollouts_environment": "goliath-test",
  "database": {{
    "kind": "neon",
    "host": "pooler.example",
    "dbname": "neondb",
    "user": "neondb_owner",
    "password": "secret:NEON_TEST_PASSWORD",
    "sslmode": "{weak_mode}"
  }},
  "schema": {{"apply": "none"}}
}}
""",
        encoding="utf-8",
    )
    try:
        proc = subprocess.run(
            [
                "bash",
                str(REPO_ROOT / "scripts/deploy_target.sh"),
                "--target",
                target_name,
                "--component",
                "schema",
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        profile.unlink(missing_ok=True)
    assert proc.returncode != 0
    assert "database.sslmode must be verify-full or verify-ca" in proc.stderr
