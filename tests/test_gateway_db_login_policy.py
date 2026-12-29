"""O1 — Gateway least-privilege DB login (goliath_gateway) policy tests."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_checked_in_target_profiles_use_gateway_role_and_verified_tls() -> None:
    targets_dir = REPO_ROOT / "deploy" / "targets"
    profiles = [p for p in sorted(targets_dir.glob("*.json")) if p.name != "target.schema.json"]
    assert profiles
    for path in profiles:
        doc = json.loads(path.read_text(encoding="utf-8"))
        gw = doc.get("gateway") or {}
        assert gw.get("db_login") in ("gateway_role", "openbao_issued"), (
            f"{path.name} must set gateway.db_login=gateway_role or openbao_issued"
        )
        db = doc.get("database") or {}
        assert db.get("sslmode") in ("verify-full", "verify-ca"), (
            f"{path.name} must set verified database.sslmode"
        )


def test_deploy_target_refuses_owner_login_on_real_data_target() -> None:
    target_name = f"tmp-real-data-owner-{os.getpid()}"
    profile = REPO_ROOT / "deploy" / "targets" / f"{target_name}.json"
    profile.write_text(
        json.dumps(
            {
                "name": target_name,
                "rollouts_environment": "goliath-prod",
                "real_data": True,
                "gateway": {
                    "db_login": "owner",
                    "public_base_url": "https://gateway.example.com/v1",
                },
                "database": {
                    "kind": "neon",
                    "host": "pooler.example",
                    "dbname": "neondb",
                    "user": "neondb_owner",
                    "password": "secret:NEON_TEST_PASSWORD",
                    "sslmode": "verify-full",
                },
                "schema": {"apply": "none"},
            },
            indent=2,
        )
        + "\n",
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
                "gateway",
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        profile.unlink(missing_ok=True)
    assert proc.returncode != 0
    assert "Refusing gateway.db_login=owner on real_data target" in proc.stderr


def test_goliath_test_dry_run_shows_openbao_issued() -> None:
    proc = subprocess.run(
        [
            "bash",
            str(REPO_ROOT / "scripts/deploy_target.sh"),
            "--target",
            "goliath-test",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "db_login=openbao_issued" in proc.stdout
