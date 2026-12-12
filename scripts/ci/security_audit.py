"""CI dependency vulnerability and time-bounded exception auditor (O3 / W1 format)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

SEVERITY_ORDER: dict[str, int] = {
    "info": 0,
    "low": 1,
    "moderate": 2,
    "high": 3,
    "critical": 4,
}

REQUIRED_EXCEPTION_FIELDS = (
    "id",
    "package",
    "ecosystem",
    "reason",
    "owner",
    "approved_by",
    "expires_at_utc",
)


class SecurityAuditError(ValueError):
    """Raised when security exception config or audit findings fail policy."""


@dataclass(frozen=True)
class SecurityException:
    vuln_id: str
    package: str
    ecosystem: str
    reason: str
    owner: str
    approved_by: str
    expires_at_utc: datetime


def parse_utc_timestamp(raw: str) -> datetime:
    """Parse an explicit UTC ISO-8601 timestamp (must end in Z or +00:00)."""
    text = raw.strip()
    if not text:
        raise SecurityAuditError("expires_at_utc must be non-empty")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise SecurityAuditError(f"Invalid UTC timestamp {raw!r}: {exc}") from exc
    if dt.tzinfo is None or dt.utcoffset() != timezone.utc.utcoffset(dt):
        raise SecurityAuditError(f"Timestamp {raw!r} must have explicit UTC offset")
    return dt.astimezone(timezone.utc)


def load_exceptions(
    path: Path,
    *,
    now_utc: datetime | None = None,
) -> list[SecurityException]:
    """Load and validate `.github/security-exceptions.json`, failing on expired entries."""
    now = now_utc or datetime.now(timezone.utc)
    if not path.is_file():
        raise SecurityAuditError(f"Missing security exceptions file: {path}")
    try:
        raw_data: Any = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SecurityAuditError(f"Malformed JSON in {path}: {exc}") from exc

    if not isinstance(raw_data, dict) or not isinstance(raw_data.get("exceptions"), list):
        raise SecurityAuditError(f"{path} must contain a JSON object with an 'exceptions' list")

    parsed: list[SecurityException] = []
    for idx, entry in enumerate(raw_data["exceptions"]):
        if not isinstance(entry, dict):
            raise SecurityAuditError(f"Exception entry at index {idx} must be an object")
        for field in REQUIRED_EXCEPTION_FIELDS:
            val = entry.get(field)
            if not isinstance(val, str) or not val.strip():
                raise SecurityAuditError(
                    f"Exception entry at index {idx} missing non-empty string field {field!r}"
                )
        ecosystem = entry["ecosystem"].strip().lower()
        if ecosystem not in ("pip", "npm"):
            raise SecurityAuditError(
                f"Exception entry at index {idx} has invalid ecosystem {ecosystem!r}; expected 'pip' or 'npm'"
            )
        expires_at = parse_utc_timestamp(entry["expires_at_utc"])
        if expires_at <= now:
            raise SecurityAuditError(
                f"Security exception {entry['id']!r} for {ecosystem}:{entry['package']} expired at {expires_at.isoformat()}"
            )
        parsed.append(
            SecurityException(
                vuln_id=entry["id"].strip(),
                package=entry["package"].strip().lower(),
                ecosystem=ecosystem,
                reason=entry["reason"].strip(),
                owner=entry["owner"].strip(),
                approved_by=entry["approved_by"].strip(),
                expires_at_utc=expires_at,
            )
        )
    return parsed


def _is_excepted(
    exceptions: list[SecurityException],
    *,
    ecosystem: str,
    package: str,
    vuln_ids: set[str],
) -> bool:
    pkg_lower = package.strip().lower()
    for exc in exceptions:
        if exc.ecosystem != ecosystem or exc.package != pkg_lower:
            continue
        if exc.vuln_id in vuln_ids:
            return True
    return False


def evaluate_pip_audit(
    report_path: Path,
    exceptions: list[SecurityException],
) -> list[str]:
    """Return human-readable failure lines for unexcepted pip-audit vulnerabilities."""
    data: Any = json.loads(report_path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        deps = data.get("dependencies", [])
    elif isinstance(data, list):
        deps = data
    else:
        raise SecurityAuditError(f"Unexpected pip-audit JSON root type in {report_path}")

    failures: list[str] = []
    for dep in deps:
        if not isinstance(dep, dict):
            continue
        pkg = str(dep.get("name", ""))
        version = str(dep.get("version", ""))
        vulns = dep.get("vulns") or []
        if not isinstance(vulns, list):
            continue
        for vuln in vulns:
            if not isinstance(vuln, dict):
                continue
            vuln_id = str(vuln.get("id", "")).strip()
            aliases = {
                str(a).strip()
                for a in (vuln.get("aliases") or [])
                if isinstance(a, str) and a.strip()
            }
            candidate_ids = ({vuln_id} if vuln_id else set()) | aliases
            if _is_excepted(exceptions, ecosystem="pip", package=pkg, vuln_ids=candidate_ids):
                continue
            failures.append(f"pip:{pkg}=={version} {vuln_id or ','.join(sorted(candidate_ids))}")
    return failures


def evaluate_npm_audit(
    report_path: Path,
    exceptions: list[SecurityException],
    *,
    fail_on: str = "high",
) -> list[str]:
    """Return failure lines for unexcepted npm audit findings at or above fail_on severity."""
    threshold = SEVERITY_ORDER.get(fail_on.lower())
    if threshold is None:
        raise SecurityAuditError(f"Unsupported severity threshold: {fail_on!r}")

    data: Any = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SecurityAuditError(f"Unexpected npm audit JSON root type in {report_path}")

    vulns_map = data.get("vulnerabilities")
    if vulns_map is None:
        return []
    if not isinstance(vulns_map, dict):
        raise SecurityAuditError(f"Unexpected npm audit vulnerabilities shape in {report_path}")

    failures: list[str] = []
    for pkg_key, details in vulns_map.items():
        if not isinstance(details, dict):
            continue
        severity = str(details.get("severity", "info")).lower()
        sev_rank = SEVERITY_ORDER.get(severity, 0)
        if sev_rank < threshold:
            continue
        pkg_name = str(details.get("name", pkg_key)).strip()
        via = details.get("via") or []
        vuln_ids: set[str] = set()
        if isinstance(via, list):
            for item in via:
                if isinstance(item, dict):
                    source = item.get("source")
                    if source is not None:
                        vuln_ids.add(str(source))
                    url = item.get("url")
                    if isinstance(url, str) and "GHSA-" in url:
                        vuln_ids.add("GHSA-" + url.split("GHSA-", 1)[1].split("/", 1)[0])
        if _is_excepted(exceptions, ecosystem="npm", package=pkg_name, vuln_ids=vuln_ids):
            continue
        id_label = ",".join(sorted(vuln_ids)) if vuln_ids else "advisory"
        failures.append(f"npm:{pkg_name} ({severity}) {id_label}")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate security exceptions and dependency audit reports."
    )
    parser.add_argument(
        "--exceptions-file",
        type=Path,
        default=Path(".github/security-exceptions.json"),
    )
    parser.add_argument(
        "--check-exceptions",
        action="store_true",
        help="Validate security exceptions file and ensure no entries are expired.",
    )
    parser.add_argument("--pip-audit-json", type=Path, default=None)
    parser.add_argument("--npm-audit-json", type=Path, default=None)
    parser.add_argument(
        "--fail-on",
        default="high",
        choices=("low", "moderate", "high", "critical"),
        help="Minimum npm audit severity that fails CI (default: high).",
    )
    parser.add_argument("--now-utc", type=str, default=None)
    args = parser.parse_args(argv)

    try:
        now_dt = parse_utc_timestamp(args.now_utc) if args.now_utc else datetime.now(timezone.utc)
        exceptions = load_exceptions(args.exceptions_file, now_utc=now_dt)

        findings: list[str] = []
        if args.pip_audit_json is not None:
            findings.extend(evaluate_pip_audit(args.pip_audit_json, exceptions))
        if args.npm_audit_json is not None:
            findings.extend(
                evaluate_npm_audit(args.npm_audit_json, exceptions, fail_on=args.fail_on)
            )

        if findings:
            print("Unexcepted dependency vulnerabilities detected:", file=sys.stderr)
            for item in findings:
                print(f"  - {item}", file=sys.stderr)
            return 1

        if args.check_exceptions:
            print(f"Security exceptions valid ({len(exceptions)} active entries).")
        return 0
    except SecurityAuditError as exc:
        print(f"Security audit error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
