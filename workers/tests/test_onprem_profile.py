"""Unit tests for HIPAA O16 on-prem worker profile startup validation and release verification."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Dict

import pytest

from methyl_domain.egress_policy import (
    EgressPolicy,
    OnPremConfigurationError,
    is_on_prem_worker_profile,
    validate_on_prem_worker_startup,
)
from methyl_domain.release_verify import (
    ReleaseVerificationError,
    main as release_verify_main,
    verify_release_bundle,
)
from methyl_worker.__main__ import main as worker_main
from methyl_worker.client import WorkflowRestClient


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_valid_release(tmp_path: Path) -> Path:
    rel = tmp_path / "release-1.0.0"
    rel.mkdir(parents=True, exist_ok=True)
    wheel = rel / "wheels" / "goliath_worker-1.0.0-py3-none-any.whl"
    wheel.parent.mkdir(parents=True, exist_ok=True)
    wheel.write_bytes(b"synthetic-wheel-bytes")

    tarball = rel / "goliath-extractor-amd64.tar.gz"
    tarball.write_bytes(b"synthetic-tarball-bytes")

    sql_dir = rel / "omics-sql" / "sql_pg"
    sql_dir.mkdir(parents=True, exist_ok=True)
    sql_file = sql_dir / "omics_remote_admin_session.sql"
    sql_file.write_text("-- synthetic sql\nSELECT 1;\n", encoding="utf-8")
    (rel / "omics-sql" / "manifest.sha256").write_text(
        f"{_sha256_bytes(sql_file.read_bytes())}  sql_pg/omics_remote_admin_session.sql\n",
        encoding="utf-8",
    )

    sbom_doc = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "components": [
            {"type": "library", "name": "methyl-domain", "version": "1.0.0"},
            {"type": "application", "name": "goliath-worker", "version": "1.0.0"},
        ],
    }
    sbom_path = rel / "sbom.cdx.json"
    sbom_bytes = json.dumps(sbom_doc, indent=2).encode("utf-8")
    sbom_path.write_bytes(sbom_bytes)
    sbom_sha = _sha256_bytes(sbom_bytes)

    manifest = {
        "version": "1.0.0-test",
        "sbom": "sbom.cdx.json",
        "sbom_sha256": sbom_sha,
        "artifacts": {
            "amd64": {
                "tarball": "goliath-extractor-amd64.tar.gz",
                "sha256": _sha256_bytes(tarball.read_bytes()),
            }
        },
    }
    (rel / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (rel / "SHA256SUMS").write_text(
        f"{_sha256_bytes(wheel.read_bytes())}  wheels/goliath_worker-1.0.0-py3-none-any.whl\n"
        f"{sbom_sha}  sbom.cdx.json\n",
        encoding="utf-8",
    )
    return rel


def test_on_prem_profile_detection() -> None:
    assert is_on_prem_worker_profile({"GOLIATH_WORKER_PROFILE": "on_prem"}) is True
    assert is_on_prem_worker_profile({"GOLIATH_WORKER_PROFILE": "on-prem"}) is True
    assert is_on_prem_worker_profile({"GOLIATH_WORKER_PROFILE": "ONPREM"}) is True
    assert is_on_prem_worker_profile({"GOLIATH_WORKER_PROFILE": "cloud"}) is False
    assert is_on_prem_worker_profile({}) is False


def test_on_prem_startup_allows_clean_enforced_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOLIATH_WORKER_PROFILE", "on_prem")
    monkeypatch.setenv("GOLIATH_EGRESS_POLICY_MODE", "enforce")
    for key in (
        "GOLIATH_EGRESS_POLICY_DISABLED",
        "GOLIATH_EGRESS_BYPASS",
        "RUNPOD_API_KEY",
        "GOLIATH_START_KEEPALIVE",
        "JUPYTER_ENABLE",
        "JUPYTER_TOKEN",
        "GOLIATH_ENABLE_SSHD",
        "B2_ACCESS_KEY_ID",
        "B2_SECRET_ACCESS_KEY",
        "LONGTERM_ACCESS_KEY_ID",
        "LONGTERM_SECRET_ACCESS_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    validate_on_prem_worker_startup(api_base="https://gateway.goliathresearch.com/v1")
    policy = EgressPolicy.from_env()
    assert policy.mode == "enforce"
    client = WorkflowRestClient("https://gateway.goliathresearch.com/v1", arc_resource_id="")
    assert client.egress_policy.mode == "enforce"


@pytest.mark.parametrize(
    "bad_env",
    [
        {"GOLIATH_EGRESS_POLICY_MODE": "report_only"},
        {"GOLIATH_EGRESS_POLICY_MODE": "disabled"},
        {"GOLIATH_EGRESS_POLICY_MODE": "off"},
        {"GOLIATH_EGRESS_POLICY_DISABLED": "1"},
        {"GOLIATH_EGRESS_POLICY_DISABLED": "true"},
        {"GOLIATH_EGRESS_BYPASS": "1"},
        {"RUNPOD_API_KEY": "rp-secret"},
        {"GOLIATH_START_KEEPALIVE": "/start.sh"},
        {"JUPYTER_ENABLE": "1"},
        {"JUPYTER_TOKEN": "jup-secret"},
        {"GOLIATH_ENABLE_SSHD": "true"},
        {"B2_ACCESS_KEY_ID": "b2-key"},
        {"B2_SECRET_ACCESS_KEY": "b2-secret"},
        {"LONGTERM_ACCESS_KEY_ID": "lt-key"},
        {"LONGTERM_SECRET_ACCESS_KEY": "lt-secret"},
    ],
)
def test_on_prem_startup_refuses_egress_disable_or_forbidden_env(
    monkeypatch: pytest.MonkeyPatch,
    bad_env: Dict[str, str],
) -> None:
    env: Dict[str, str] = {"GOLIATH_WORKER_PROFILE": "on_prem"}
    env.update(bad_env)
    with pytest.raises(OnPremConfigurationError):
        validate_on_prem_worker_startup(env, api_base="https://gateway.goliathresearch.com/v1")

    monkeypatch.setenv("GOLIATH_WORKER_PROFILE", "on_prem")
    for key, val in bad_env.items():
        monkeypatch.setenv(key, val)
    with pytest.raises(OnPremConfigurationError):
        WorkflowRestClient("https://gateway.goliathresearch.com/v1", arc_resource_id="")


def test_on_prem_refuses_report_only_policy_object_and_http_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GOLIATH_WORKER_PROFILE", "on_prem")
    monkeypatch.setenv("GOLIATH_EGRESS_POLICY_MODE", "enforce")
    with pytest.raises(OnPremConfigurationError):
        EgressPolicy(mode="report_only")

    with pytest.raises(OnPremConfigurationError):
        validate_on_prem_worker_startup(
            {"GOLIATH_WORKER_PROFILE": "on_prem"},
            api_base="http://127.0.0.1:8080/v1",
        )


def test_worker_cli_refuses_to_start_on_prem_with_egress_disabled(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GOLIATH_WORKER_PROFILE", "on_prem")
    monkeypatch.setenv("GOLIATH_EGRESS_POLICY_MODE", "report_only")
    rc = worker_main(
        [
            "poll",
            "--worker-id",
            "1",
            "--worker-token",
            "tok",
            "--api-base",
            "https://gateway.goliathresearch.com/v1",
        ]
    )
    assert rc == 2
    assert "On-prem worker refuses to start" in capsys.readouterr().err

    monkeypatch.setenv("GOLIATH_EGRESS_POLICY_MODE", "enforce")
    monkeypatch.setenv("GOLIATH_EGRESS_POLICY_DISABLED", "1")
    rc_enroll = worker_main(
        [
            "enroll",
            "--cluster",
            "partner-site-a",
            "--key",
            "worker-1",
            "--api-base",
            "https://gateway.goliathresearch.com/v1",
        ]
    )
    assert rc_enroll == 2
    assert "On-prem worker refuses to start" in capsys.readouterr().err


def test_release_verify_succeeds_for_valid_bundle(tmp_path: Path) -> None:
    rel = _make_valid_release(tmp_path)
    result = verify_release_bundle(rel)
    assert result.version == "1.0.0-test"
    assert result.verified_files == 4
    assert result.sbom_spec_version == "1.5"
    assert result.sbom_component_count == 2
    assert release_verify_main(["--release-dir", str(rel)]) == 0


def test_release_verify_rejects_tampered_artifact_and_missing_sbom(tmp_path: Path) -> None:
    rel = _make_valid_release(tmp_path)
    (rel / "goliath-extractor-amd64.tar.gz").write_bytes(b"tampered-bytes")
    with pytest.raises(ReleaseVerificationError, match="SHA-256 mismatch"):
        verify_release_bundle(rel)
    assert release_verify_main(["--release-dir", str(rel)]) == 1

    rel2 = _make_valid_release(tmp_path / "case2")
    (rel2 / "sbom.cdx.json").unlink()
    with pytest.raises(ReleaseVerificationError, match="Missing file|SBOM"):
        verify_release_bundle(rel2)


def test_release_verify_rejects_invalid_sbom_and_path_traversal(tmp_path: Path) -> None:
    rel = _make_valid_release(tmp_path / "bad_sbom")
    bad_sbom = json.dumps({"bomFormat": "SPDX", "specVersion": "2.3", "components": []}).encode("utf-8")
    (rel / "sbom.cdx.json").write_bytes(bad_sbom)
    bad_sha = _sha256_bytes(bad_sbom)
    manifest = json.loads((rel / "manifest.json").read_text(encoding="utf-8"))
    manifest["sbom_sha256"] = bad_sha
    (rel / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    wheel_sha = _sha256_bytes((rel / "wheels" / "goliath_worker-1.0.0-py3-none-any.whl").read_bytes())
    (rel / "SHA256SUMS").write_text(
        f"{wheel_sha}  wheels/goliath_worker-1.0.0-py3-none-any.whl\n{bad_sha}  sbom.cdx.json\n",
        encoding="utf-8",
    )
    with pytest.raises(ReleaseVerificationError, match="CycloneDX"):
        verify_release_bundle(rel)

    rel_trav = _make_valid_release(tmp_path / "trav")
    (rel_trav / "SHA256SUMS").write_text(f"{'a' * 64}  ../escape.txt\n", encoding="utf-8")
    with pytest.raises(ReleaseVerificationError, match="Unsafe relative path"):
        verify_release_bundle(rel_trav)
