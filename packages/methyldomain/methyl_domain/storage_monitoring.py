"""External storage provider access-log parsing (S6) and Tier-2 content scanning (S9).

All functions operate on de-identified Tier-2 metadata/logs only:
- Provider access-log parsers emit only requester, canonical operation, object key,
  UTC timestamp, result, HTTP status, and byte count — never object content.
- Tier-2 content scanners return only closed ``rule_hit`` codes and target references,
  never echoing raw PHI values into findings, logs, or exceptions.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from methyl_domain.coded_ids import STORAGE_OBJECT_KEY_RE, check_identifier_code

ALLOWED_PROVIDER_METADATA_KEYS: frozenset[str] = frozenset(
    {"content-sha256", "format-version"}
)

_FORBIDDEN_LOG_CONTENT_KEYS: frozenset[str] = frozenset(
    {"content", "body", "payload", "raw_body", "object_bytes"}
)

_S3_OP_MAP: dict[str, str] = {
    "REST.GET.OBJECT": "read",
    "REST.HEAD.OBJECT": "head",
    "REST.PUT.OBJECT": "write",
    "REST.POST.OBJECT": "write",
    "REST.POST.UPLOADS": "write",
    "REST.PUT.PART": "write",
    "REST.POST.UPLOAD": "write",
    "REST.DELETE.OBJECT": "delete",
    "REST.GET.BUCKET": "list",
    "REST.COPY.OBJECT": "copy",
    "GET": "read",
    "HEAD": "head",
    "PUT": "write",
    "POST": "write",
    "DELETE": "delete",
    "LIST": "list",
    "COPY": "copy",
    "PRESIGN": "presign",
    "read": "read",
    "write": "write",
    "list": "list",
    "delete": "delete",
    "head": "head",
    "copy": "copy",
    "presign": "presign",
}

# Standard S3/B2 server access log line pattern (selected fields).
_S3_ACCESS_LOG_RE = re.compile(
    r'^(?P<owner>\S+)\s+(?P<bucket>\S+)\s+\[(?P<ts>[^\]]+)\]\s+'
    r'(?P<ip>\S+)\s+(?P<requester>\S+)\s+(?P<req_id>\S+)\s+'
    r'(?P<op>\S+)\s+(?P<key>\S+)\s+"[^"]*"\s+'
    r'(?P<status>\d{3}|-)\s+\S+\s+(?P<bytes>\d+|-)'
)

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_SSN_RE = re.compile(r"(?:^|[^0-9])\d{3}-\d{2}-\d{4}(?:[^0-9]|$)")
_PHONE_RE = re.compile(
    r"(?:^|[^0-9])(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?:[^0-9]|$)"
)
_DATE_ISO_RE = re.compile(
    r"(?:^|[^0-9])(19\d{2}|20\d{2})[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12]\d|3[01])(?:[^0-9]|$)"
)
_DATE_US_RE = re.compile(
    r"(?:^|[^0-9])(0?[1-9]|1[0-2])[-/.](0?[1-9]|[12]\d|3[01])[-/.](19\d{2}|20\d{2})(?:[^0-9]|$)"
)
_DATE_DMY_RE = re.compile(
    r"(?:^|[^0-9])(0?[1-9]|[12]\d|3[01])[-/.](0?[1-9]|1[0-2])[-/.](19\d{2}|20\d{2})(?:[^0-9]|$)"
)
_DATE_COMPACT_RE = re.compile(
    r"(?:^|[^0-9a-fA-F])(19\d{2}|20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:[^0-9a-fA-F]|$)"
)
_MONTH_NAME_RE = re.compile(
    r"(?:^|[^A-Za-z])(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"[\s,./-]+\d{1,2}(?:[\s,./-]+(?:19|20)?\d{2})?(?:[^0-9]|$)",
    re.IGNORECASE,
)
_MRN_RE = re.compile(r"(?:^|[^A-Za-z0-9])mrn[-_:\s]*\d{4,}(?:[^0-9]|$)", re.IGNORECASE)
_TITLE_NAME_RE = re.compile(
    r"(?:^|[^A-Za-z])(?:mr|mrs|ms|miss|dr|prof)\.?\s+[A-Z][a-z]{1,24}(?:[^A-Za-z]|$)",
    re.IGNORECASE,
)
_COMMA_NAME_RE = re.compile(r"(?:^|[^A-Za-z])[A-Z][a-z]{1,24},\s*[A-Z][a-z]{1,24}(?:[^A-Za-z]|$)")
_PAIR_NAME_RE = re.compile(
    r"(?:^|[^A-Za-z0-9])([A-Z][a-z]{1,24})[\s_-]([A-Z][a-z]{1,24})(?:[^A-Za-z0-9]|$)"
)

_SAFE_CAPITALIZED_WORDS: frozenset[str] = frozenset(
    {
        "north",
        "south",
        "east",
        "west",
        "united",
        "new",
        "sample",
        "study",
        "file",
        "format",
        "content",
        "manifest",
        "matrix",
        "methylation",
        "genome",
        "align",
        "quality",
        "control",
        "status",
        "result",
        "active",
        "verified",
        "unknown",
        "prostate",
        "breast",
        "lung",
        "colon",
        "cancer",
        "healthy",
        "normal",
        "tumor",
        "blood",
        "plasma",
        "tissue",
        "northeast",
        "midwest",
        "non",
    }
)


@dataclass(frozen=True)
class ProviderAccessLogEntry:
    """Normalized provider-side access log row (S6; never carries object content)."""

    provider_event_id: str
    requester: str
    operation: str
    object_key: str
    accessed_at_utc: str
    result: str
    http_status: int | None = None
    bytes_transferred: int | None = None

    def to_ingest_dict(self) -> dict[str, Any]:
        return {
            "provider_event_id": self.provider_event_id,
            "requester": self.requester,
            "operation": self.operation,
            "object_key": self.object_key,
            "accessed_at_utc": self.accessed_at_utc,
            "result": self.result,
            "http_status": self.http_status,
            "bytes_transferred": self.bytes_transferred,
        }


@dataclass(frozen=True)
class Tier2ScanFinding:
    """Closed-code S9 content-scan finding (never contains raw PHI)."""

    target_source: str
    target_ref: str
    rule_hit: str


def _canonical_operation(raw_op: str) -> str:
    op = _S3_OP_MAP.get(raw_op.strip()) or _S3_OP_MAP.get(raw_op.strip().upper())
    if op is None:
        raise ValueError(f"unsupported_provider_log_operation:{raw_op.strip()}")
    return op


def _http_status_to_result(status: int | None) -> str:
    if status is None:
        return "allowed"
    if 200 <= status < 400:
        return "allowed"
    if status in (401, 403):
        return "denied"
    return "error"


def _parse_utc_iso(raw_ts: str) -> str:
    cleaned = raw_ts.strip()
    if cleaned.endswith("Z"):
        dt = datetime.fromisoformat(cleaned[:-1] + "+00:00")
    else:
        dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_s3_server_access_log(log_text: str) -> list[ProviderAccessLogEntry]:
    """Parse S3/B2 server access log lines into normalized S6 ingest entries."""
    entries: list[ProviderAccessLogEntry] = []
    for raw_line in log_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = _S3_ACCESS_LOG_RE.match(line)
        if not m:
            raise ValueError("unparseable_s3_server_access_log_line")
        ts_raw = m.group("ts")
        dt = datetime.strptime(ts_raw, "%d/%b/%Y:%H:%M:%S %z").astimezone(timezone.utc)
        status_raw = m.group("status")
        http_status = None if status_raw == "-" else int(status_raw)
        bytes_raw = m.group("bytes")
        bytes_transferred = None if bytes_raw == "-" else int(bytes_raw)
        entries.append(
            ProviderAccessLogEntry(
                provider_event_id=m.group("req_id"),
                requester=m.group("requester"),
                operation=_canonical_operation(m.group("op")),
                object_key=m.group("key"),
                accessed_at_utc=dt.isoformat().replace("+00:00", "Z"),
                result=_http_status_to_result(http_status),
                http_status=http_status,
                bytes_transferred=bytes_transferred,
            )
        )
    return entries


def parse_json_provider_log(jsonl_text: str) -> list[ProviderAccessLogEntry]:
    """Parse JSON-lines provider/partner access logs into normalized S6 ingest entries.

    Refuses any record containing object content fields (``content``, ``body``, ``payload``).
    """
    entries: list[ProviderAccessLogEntry] = []
    for raw_line in jsonl_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        rec = json.loads(line)
        if not isinstance(rec, dict):
            raise ValueError("provider_log_json_line_must_be_object")
        if _FORBIDDEN_LOG_CONTENT_KEYS.intersection(rec.keys()):
            raise ValueError("provider_log_must_not_contain_object_content")
        http_status = rec.get("http_status")
        status_int = int(http_status) if http_status is not None else None
        bytes_val = rec.get("bytes_transferred")
        bytes_int = int(bytes_val) if bytes_val is not None else None
        result = str(rec.get("result") or _http_status_to_result(status_int)).strip().lower()
        if result not in {"allowed", "denied", "error"}:
            raise ValueError(f"invalid_provider_log_result:{result}")
        entries.append(
            ProviderAccessLogEntry(
                provider_event_id=str(rec.get("provider_event_id") or ""),
                requester=str(rec["requester"]).strip(),
                operation=_canonical_operation(str(rec["operation"])),
                object_key=str(rec["object_key"]).strip(),
                accessed_at_utc=_parse_utc_iso(str(rec["accessed_at_utc"])),
                result=result,
                http_status=status_int,
                bytes_transferred=bytes_int,
            )
        )
    return entries


def scan_tier2_text(text: str) -> str | None:
    """Return a closed PHI/identifier rule code if ``text`` matches a deny-pattern, else None."""
    if not text or not text.strip():
        return None
    if _EMAIL_RE.search(text):
        return "phi_email"
    if _SSN_RE.search(text):
        return "phi_ssn"
    if _PHONE_RE.search(text):
        return "phi_phone"
    if (
        _DATE_ISO_RE.search(text)
        or _DATE_US_RE.search(text)
        or _DATE_DMY_RE.search(text)
        or _DATE_COMPACT_RE.search(text)
        or _MONTH_NAME_RE.search(text)
    ):
        return "phi_full_date"
    if _MRN_RE.search(text):
        return "phi_mrn"
    if _TITLE_NAME_RE.search(text) or _COMMA_NAME_RE.search(text):
        return "phi_personal_name"
    for match in _PAIR_NAME_RE.finditer(text):
        first = match.group(1).lower()
        second = match.group(2).lower()
        if first not in _SAFE_CAPITALIZED_WORDS and second not in _SAFE_CAPITALIZED_WORDS:
            return "phi_personal_name"
    return None


def scan_tier2_storage_artifact(
    *,
    object_key: str | None = None,
    provider_metadata: Mapping[str, str] | None = None,
    manifest_text: str | None = None,
    log_text: str | None = None,
    storage_audit_keys: Sequence[tuple[str, str]] = (),
) -> list[Tier2ScanFinding]:
    """Scan Tier-2 storage keys, provider metadata, manifests, logs, and audit keys (S9)."""
    findings: list[Tier2ScanFinding] = []

    if object_key is not None:
        rule = scan_tier2_text(object_key)
        if rule is None and not STORAGE_OBJECT_KEY_RE.match(object_key.strip()):
            rule = "invalid_object_key_format"
        if rule is not None:
            findings.append(Tier2ScanFinding("stored_object_key", "object_key", rule))

    if provider_metadata is not None:
        for k, v in provider_metadata.items():
            if k.lower() not in ALLOWED_PROVIDER_METADATA_KEYS:
                findings.append(
                    Tier2ScanFinding(
                        "provider_metadata", "metadata_key", "disallowed_provider_metadata_key"
                    )
                )
            rule = scan_tier2_text(str(v))
            if rule is not None:
                findings.append(Tier2ScanFinding("provider_metadata", "metadata_value", rule))

    if manifest_text:
        for idx, line in enumerate(manifest_text.splitlines(), start=1):
            rule = scan_tier2_text(line)
            if rule is not None:
                findings.append(Tier2ScanFinding("manifest", f"manifest:line:{idx}", rule))

    if log_text:
        for idx, line in enumerate(log_text.splitlines(), start=1):
            rule = scan_tier2_text(line)
            if rule is not None:
                findings.append(Tier2ScanFinding("log_file", f"log_file:line:{idx}", rule))

    for audit_ref, audit_key in storage_audit_keys:
        rule = scan_tier2_text(audit_key)
        if rule is None and not STORAGE_OBJECT_KEY_RE.match(audit_key.strip()):
            rule = "invalid_object_key_format"
        if rule is not None:
            findings.append(Tier2ScanFinding("storage_access_audit_key", audit_ref, rule))

    return findings


def scan_results_row(row: Mapping[str, Any], *, row_ref: str = "row") -> list[Tier2ScanFinding]:
    """Scan a results-tier clinical row for Safe Harbor or PHI violations (S9)."""
    findings: list[Tier2ScanFinding] = []
    for code_field in ("subject_code", "sample_code"):
        val = row.get(code_field)
        if val is not None:
            code_rule = check_identifier_code(str(val))
            if code_rule is not None:
                findings.append(
                    Tier2ScanFinding(
                        "results_clinical_record", f"{row_ref}:{code_field}", code_rule.value
                    )
                )
            else:
                text_rule = scan_tier2_text(str(val))
                if text_rule is not None:
                    findings.append(
                        Tier2ScanFinding(
                            "results_clinical_record", f"{row_ref}:{code_field}", text_rule
                        )
                    )

    age = row.get("age_at_collection")
    if isinstance(age, (int, float)) and not isinstance(age, bool) and (age < 0 or age > 90):
        findings.append(
            Tier2ScanFinding(
                "results_clinical_record", f"{row_ref}:age_at_collection", "safe_harbor_age_gt_90"
            )
        )

    year = row.get("collection_year")
    if isinstance(year, int) and not isinstance(year, bool) and (year < 1900 or year > 2100):
        findings.append(
            Tier2ScanFinding(
                "results_clinical_record", f"{row_ref}:collection_year", "safe_harbor_invalid_year"
            )
        )

    contracted = row.get("contracted_values")
    if isinstance(contracted, Mapping):
        for k, v in contracted.items():
            text_rule = scan_tier2_text(str(v))
            if text_rule is not None:
                findings.append(
                    Tier2ScanFinding("results_clinical_record", f"{row_ref}:{k}", text_rule)
                )

    return findings
