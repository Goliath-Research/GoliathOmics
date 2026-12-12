"""O3 — CI security audit and time-bounded exception validator tests."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from scripts.ci.security_audit import (
    SecurityAuditError,
    evaluate_npm_audit,
    evaluate_pip_audit,
    load_exceptions,
    main,
    parse_utc_timestamp,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_repo_security_exceptions_file_is_valid() -> None:
    path = REPO_ROOT / ".github" / "security-exceptions.json"
    assert path.is_file()
    entries = load_exceptions(path)
    assert isinstance(entries, list)


def test_parse_utc_timestamp_requires_explicit_utc() -> None:
    dt = parse_utc_timestamp("2027-01-01T00:00:00Z")
    assert dt == datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    dt2 = parse_utc_timestamp("2027-01-01T00:00:00+00:00")
    assert dt2 == dt

    with pytest.raises(SecurityAuditError):
        parse_utc_timestamp("2027-01-01T00:00:00")
    with pytest.raises(SecurityAuditError):
        parse_utc_timestamp("2027-01-01T00:00:00-05:00")


def test_load_exceptions_rejects_expired_and_malformed(tmp_path: Path) -> None:
    now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
    expired = tmp_path / "expired.json"
    expired.write_text(
        json.dumps(
            {
                "exceptions": [
                    {
                        "id": "CVE-2025-0001",
                        "package": "requests",
                        "ecosystem": "pip",
                        "reason": "test",
                        "owner": "sec",
                        "approved_by": "lead",
                        "expires_at_utc": "2026-12-01T00:00:00Z",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(SecurityAuditError, match="expired"):
        load_exceptions(expired, now_utc=now)

    missing_field = tmp_path / "missing.json"
    missing_field.write_text(
        json.dumps({"exceptions": [{"id": "CVE-1", "package": "foo", "ecosystem": "pip"}]}),
        encoding="utf-8",
    )
    with pytest.raises(SecurityAuditError, match="missing non-empty string field"):
        load_exceptions(missing_field, now_utc=now)


def test_pip_audit_fails_on_known_vulnerable_fixture_and_honors_active_exception(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
    vuln_report = tmp_path / "pip-audit-vuln.json"
    vuln_report.write_text(
        json.dumps(
            {
                "dependencies": [
                    {
                        "name": "urllib3",
                        "version": "1.26.4",
                        "vulns": [
                            {
                                "id": "PYSEC-2021-108",
                                "aliases": ["CVE-2021-33503"],
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    empty_exc = tmp_path / "empty-exc.json"
    empty_exc.write_text('{"exceptions": []}\n', encoding="utf-8")

    # Unexcepted vulnerability fails both library and CLI.
    findings = evaluate_pip_audit(vuln_report, load_exceptions(empty_exc, now_utc=now))
    assert findings == ["pip:urllib3==1.26.4 PYSEC-2021-108"]
    assert (
        main(
            [
                "--exceptions-file",
                str(empty_exc),
                "--pip-audit-json",
                str(vuln_report),
                "--now-utc",
                "2026-12-12T12:00:00Z",
            ]
        )
        == 1
    )

    # Active exception matching CVE alias suppresses finding.
    active_exc = tmp_path / "active-exc.json"
    active_exc.write_text(
        json.dumps(
            {
                "exceptions": [
                    {
                        "id": "CVE-2021-33503",
                        "package": "urllib3",
                        "ecosystem": "pip",
                        "reason": "pinned transitive dependency awaiting upstream bump",
                        "owner": "omics-eng",
                        "approved_by": "security-lead",
                        "expires_at_utc": "2027-01-15T00:00:00Z",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert evaluate_pip_audit(vuln_report, load_exceptions(active_exc, now_utc=now)) == []
    assert (
        main(
            [
                "--exceptions-file",
                str(active_exc),
                "--check-exceptions",
                "--pip-audit-json",
                str(vuln_report),
                "--now-utc",
                "2026-12-12T12:00:00Z",
            ]
        )
        == 0
    )


def test_npm_audit_severity_threshold(tmp_path: Path) -> None:
    report = tmp_path / "npm-audit.json"
    report.write_text(
        json.dumps(
            {
                "vulnerabilities": {
                    "lowpkg": {"name": "lowpkg", "severity": "low", "via": []},
                    "highpkg": {
                        "name": "highpkg",
                        "severity": "high",
                        "via": [{"source": 12345, "url": "https://github.com/advisories/GHSA-xxxx-yyyy-zzzz"}],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    findings = evaluate_npm_audit(report, [], fail_on="high")
    assert len(findings) == 1
    assert "npm:highpkg (high)" in findings[0]
