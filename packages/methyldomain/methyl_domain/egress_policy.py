"""Worker outbound egress check and content-free ledger (HIPAA O9).

Implements Meta class ``omics/EgressPolicy`` with ``check()`` and a read-only
``EgressLedger`` recording only ``message_kind``, ``payload_sha256``, ``decision``,
and ``rule_hit`` — never payload content.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, FrozenSet, List, Literal, Mapping, Optional, Tuple

from .coded_ids import is_valid_storage_object_key

EgressMode = Literal["enforce", "report_only"]
EgressDecision = Literal["allowed", "blocked", "would_block"]

# Closed allow-list of outbound message kinds and their allowed top-level payload keys.
ALLOWED_MESSAGE_FIELDS: Mapping[str, FrozenSet[str]] = {
    "claim": frozenset({"worker_id", "max_lease_seconds", "capability"}),
    "result": frozenset({"worker_id", "result_code", "output_json"}),
    "fail_task": frozenset({"worker_id", "error_code", "error_message"}),
    "heartbeat": frozenset({"worker_id", "extend_seconds"}),
    "enrollment": frozenset(
        {
            "cluster_key",
            "external_worker_key",
            "capabilities",
            "arc_resource_id",
            "worker_id",
            "timeout_seconds",
            "program_id",
        }
    ),
    "storage_audit": frozenset(
        {
            "worker_id",
            "storage_endpoint_name",
            "provider",
            "bucket_or_container",
            "object_key",
            "operation",
            "occurred_at_utc",
            "bytes_transferred",
            "node_execution_id",
            "workflow_instance_id",
            "object_version_id",
            "content_sha256",
            "outcome",
            "error_code",
            "correlation_id",
        }
    ),
    "storage_credentials": frozenset(
        {
            "worker_id",
            "storage_endpoint_name",
            "node_execution_id",
        }
    ),
    "storage_data_key": frozenset(
        {
            "worker_id",
            "storage_endpoint_name",
            "object_key",
            "node_execution_id",
            "subject_ref",
            "data_key_id",
        }
    ),
    "workflow_create": frozenset({"workflow_version_id", "context_json", "start"}),
    "rollout_report": frozenset(
        {
            "worker_id",
            "rollout_id",
            "release_tag",
            "status",
            "code_path",
            "recorded_at_utc",
            "metrics",
        }
    ),
    "deploy_report": frozenset(
        {
            "worker_id",
            "deploy_id",
            "release_tag",
            "environment",
            "status",
            "code_path",
            "recorded_at_utc",
        }
    ),
    "log_shipping": frozenset(
        {
            "worker_id",
            "component",
            "level",
            "event_code",
            "code_path",
            "recorded_at_utc",
            "fields",
        }
    ),
}

DISALLOWED_NESTED_KEYS: FrozenSet[str] = frozenset(
    {
        "patient_name",
        "patientname",
        "full_name",
        "fullname",
        "first_name",
        "last_name",
        "dob",
        "date_of_birth",
        "dateofbirth",
        "birth_date",
        "birthdate",
        "year_born",
        "yearborn",
        "ssn",
        "social_security",
        "mrn",
        "medical_record_number",
        "email",
        "phone",
        "telephone",
        "address",
        "street",
        "city",
        "zip",
        "zipcode",
        "postal_code",
        "original_filename",
        "source_path",
        "raw_json",
    }
)

# Fields allowed to hold ISO-8601 UTC timestamps (excluded from full-date PHI rule).
_UTC_TIMESTAMP_FIELDS: FrozenSet[str] = frozenset(
    {
        "occurred_at_utc",
        "recorded_at_utc",
        "processed_at_utc",
        "uploaded_at",
        "uploaded_at_utc",
        "created_at_utc",
        "admitted_at_utc",
        "ts_utc",
    }
)

# Fields allowed to hold Azure Resource Manager resource IDs (starts with /subscriptions/...).
_ARM_RESOURCE_FIELDS: FrozenSet[str] = frozenset({"arc_resource_id"})

_ISO_UTC_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$")
_UUID_V4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
_ARM_ID_RE = re.compile(r"^/subscriptions/[A-Za-z0-9-]+/resourceGroups/[A-Za-z0-9._-]+/providers/[A-Za-z0-9./_-]+$")

# Identifier / path deny-patterns (O9).
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_FULL_DATE_RE = re.compile(
    r"\b(?:19|20)\d{2}[-/](?:0?[1-9]|1[0-2])[-/](?:0?[1-9]|[12]\d|3[01])\b"
    r"|\b(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])/(?:19|20)\d{2}\b"
)
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?1[-.\s])?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}(?!\w)")
_MRN_DIGIT_RUN_RE = re.compile(r"(?<![0-9a-fA-F])\d{6,}(?![0-9a-fA-F])")
_NAME_COMMA_RE = re.compile(r"\b[A-Z][a-z]{1,24},\s+[A-Z][a-z]{1,24}\b")
_NAME_TITLE_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Dr|Patient)\.?\s+[A-Z][a-z]{1,24}(?:\s+[A-Z][a-z]{1,24})?\b")
_ABS_POSIX_PATH_RE = re.compile(
    r"(?:^|[\s'\"=:(])/(?:home|Users|mnt|tmp|var|data|work|scratch|srv|opt|etc|root|Volumes)/[^\s'\")]*"
)
_WIN_PATH_RE = re.compile(r"(?:^|[\s'\"=:(])[A-Za-z]:\\[^\s'\")]*")
_FILE_URI_RE = re.compile(r"\bfile://", re.IGNORECASE)
_PATH_TRAVERSAL_RE = re.compile(r"(?:^|[/\\])\.\.(?:[/\\]|$)")


class EgressBlockedError(RuntimeError):
    """Raised when ``EgressPolicy`` in ``enforce`` mode blocks an outbound message (content-free)."""

    def __init__(self, *, message_kind: str, rule_hit: str, payload_sha256: str) -> None:
        self.message_kind = message_kind
        self.rule_hit = rule_hit
        self.payload_sha256 = payload_sha256
        super().__init__(
            f"egress_blocked:kind={message_kind}:rule={rule_hit}:sha256={payload_sha256[:16]}"
        )


class OnPremConfigurationError(RuntimeError):
    """Raised when an on-prem worker (HIPAA O16) violates mandatory security invariants."""


_ON_PREM_PROFILE_VALUES: FrozenSet[str] = frozenset({"on_prem", "on-prem", "onprem"})
_TRUTHY_ENV_VALUES: FrozenSet[str] = frozenset({"1", "true", "yes", "on"})
_FORBIDDEN_ON_PREM_ENV_KEYS: Mapping[str, str] = {
    "RUNPOD_API_KEY": "RunPod secret is prohibited on on-prem workers",
    "RUNPOD_SECRET_KEY": "RunPod secret is prohibited on on-prem workers",
    "GOLIATH_START_KEEPALIVE": "keepalive is prohibited on on-prem workers",
    "JUPYTER_ENABLE": "Jupyter is prohibited on on-prem workers",
    "JUPYTER_TOKEN": "Jupyter is prohibited on on-prem workers",
    "GOLIATH_ENABLE_SSHD": "open sshd is prohibited on on-prem workers",
    "B2_ACCESS_KEY_ID": "Goliath-held storage secret is prohibited on on-prem workers",
    "B2_SECRET_ACCESS_KEY": "Goliath-held storage secret is prohibited on on-prem workers",
    "LONGTERM_ACCESS_KEY_ID": "Goliath-held storage secret is prohibited on on-prem workers",
    "LONGTERM_SECRET_ACCESS_KEY": "Goliath-held storage secret is prohibited on on-prem workers",
}


def is_on_prem_worker_profile(env: Optional[Mapping[str, str]] = None) -> bool:
    """Return True when the worker is configured for the HIPAA O16 on-prem profile."""
    source = os.environ if env is None else env
    raw = source.get("GOLIATH_WORKER_PROFILE", "").strip().lower()
    return raw in _ON_PREM_PROFILE_VALUES


def _is_truthy_env(source: Mapping[str, str], key: str) -> bool:
    return source.get(key, "").strip().lower() in _TRUTHY_ENV_VALUES


def validate_on_prem_worker_startup(
    env: Optional[Mapping[str, str]] = None,
    *,
    api_base: Optional[str] = None,
    egress_policy: Optional["EgressPolicy"] = None,
) -> None:
    """Enforce HIPAA O16 invariants before an on-prem worker may start.

    No-op when ``GOLIATH_WORKER_PROFILE`` is not an on-prem profile.
    """
    source = os.environ if env is None else env
    if not is_on_prem_worker_profile(source):
        return

    if _is_truthy_env(source, "GOLIATH_EGRESS_POLICY_DISABLED") or _is_truthy_env(
        source, "GOLIATH_EGRESS_BYPASS"
    ):
        raise OnPremConfigurationError(
            "On-prem worker refuses to start: HIPAA O9 egress enforcement cannot be disabled or bypassed."
        )

    raw_mode = source.get("GOLIATH_EGRESS_POLICY_MODE", "").strip().lower()
    if raw_mode and raw_mode != "enforce":
        raise OnPremConfigurationError(
            f"On-prem worker refuses to start: GOLIATH_EGRESS_POLICY_MODE must be 'enforce' (got {raw_mode!r})."
        )

    if egress_policy is not None and egress_policy.mode != "enforce":
        raise OnPremConfigurationError(
            f"On-prem worker refuses to start: EgressPolicy mode must be 'enforce' (got {egress_policy.mode!r})."
        )

    for key, reason in _FORBIDDEN_ON_PREM_ENV_KEYS.items():
        val = source.get(key, "").strip()
        if not val:
            continue
        if key in {"JUPYTER_ENABLE", "GOLIATH_ENABLE_SSHD"} and val.lower() in {"0", "false", "no", "off"}:
            continue
        raise OnPremConfigurationError(f"On-prem worker refuses to start ({key}): {reason}.")

    if api_base is not None:
        normalized = api_base.strip().lower()
        if not normalized.startswith("https://"):
            raise OnPremConfigurationError(
                "On-prem worker refuses to start: gateway API base must use HTTPS (no plaintext HTTP)."
            )


@dataclass(frozen=True)
class EgressLedgerEntry:
    """Content-free read-only egress ledger entry (O9)."""

    record_id: str
    message_kind: str
    payload_sha256: str
    decision: EgressDecision
    rule_hit: str
    policy_mode: EgressMode
    recorded_at_utc: str


@dataclass(frozen=True)
class EgressCheckResult:
    """Result of ``EgressPolicy.check``."""

    allowed: bool
    decision: EgressDecision
    rule_hit: str
    message_kind: str
    payload_sha256: str
    recorded_at_utc: str


@dataclass
class EgressLedger:
    """Append-only content-free egress ledger (stores only kind, SHA-256, decision, rule hit)."""

    _entries: List[EgressLedgerEntry] = field(default_factory=list)

    def append(self, entry: EgressLedgerEntry) -> EgressLedgerEntry:
        self._entries.append(entry)
        return entry

    @property
    def entries(self) -> Tuple[EgressLedgerEntry, ...]:
        return tuple(self._entries)


def to_code_relative_path(path: Path | str, *, repo_root: Optional[Path] = None) -> str:
    """Convert a local source file path to a code-relative path safe for outbound reports (O9)."""
    p = Path(path)
    if not p.is_absolute():
        raw = p.as_posix()
        if _PATH_TRAVERSAL_RE.search(raw):
            raise ValueError("Path traversal is not allowed in code-relative paths")
        while raw.startswith("./"):
            raw = raw[2:]
        return raw
    root = repo_root.resolve() if repo_root is not None else Path(__file__).resolve().parents[3]
    try:
        return p.resolve().relative_to(root).as_posix()
    except ValueError:
        return p.name


def _canonical_payload_sha256(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _check_string_value(field_name: str, value: str) -> Optional[str]:
    clean = value.strip()
    if not clean:
        return None
    if field_name in _ARM_RESOURCE_FIELDS and _ARM_ID_RE.match(clean):
        return None
    if _UUID_V4_RE.match(clean) or _SHA256_RE.match(clean) or is_valid_storage_object_key(clean):
        return None
    if field_name in _UTC_TIMESTAMP_FIELDS and _ISO_UTC_TS_RE.match(clean):
        return None

    if _FILE_URI_RE.search(clean) or _ABS_POSIX_PATH_RE.search(clean) or _WIN_PATH_RE.search(clean):
        return "deny_absolute_path"
    if _PATH_TRAVERSAL_RE.search(clean):
        return "deny_path_traversal"
    if _SSN_RE.search(clean):
        return "deny_ssn_pattern"
    if _EMAIL_RE.search(clean):
        return "deny_email_pattern"
    if _FULL_DATE_RE.search(clean):
        return "deny_full_date_pattern"
    if _PHONE_RE.search(clean):
        return "deny_phone_pattern"
    if _NAME_COMMA_RE.search(clean) or _NAME_TITLE_RE.search(clean):
        return "deny_name_pattern"
    if _MRN_DIGIT_RUN_RE.search(clean):
        return "deny_mrn_digit_run"
    return None


def _scan_value(field_name: str, value: Any) -> Optional[str]:
    if value is None or isinstance(value, (bool, int, float)):
        return None
    if isinstance(value, str):
        return _check_string_value(field_name, value)
    if isinstance(value, Mapping):
        for k, v in value.items():
            ks = str(k)
            if ks.lower() in DISALLOWED_NESTED_KEYS:
                return "deny_disallowed_field_name"
            hit = _scan_value(ks, v)
            if hit is not None:
                return hit
        return None
    if isinstance(value, (list, tuple)):
        for item in value:
            hit = _scan_value(field_name, item)
            if hit is not None:
                return hit
        return None
    return _check_string_value(field_name, str(value))


@dataclass
class EgressPolicy:
    """Meta class ``omics/EgressPolicy`` with ``check()`` and content-free ``EgressLedger``."""

    mode: EgressMode = "enforce"
    allowed_message_fields: Mapping[str, FrozenSet[str]] = field(
        default_factory=lambda: ALLOWED_MESSAGE_FIELDS
    )
    ledger: EgressLedger = field(default_factory=EgressLedger)

    def __post_init__(self) -> None:
        if self.mode not in {"enforce", "report_only"}:
            raise ValueError(f"EgressPolicy mode must be 'enforce' or 'report_only', got {self.mode!r}")
        if is_on_prem_worker_profile() and self.mode != "enforce":
            raise OnPremConfigurationError(
                f"On-prem worker refuses to start: EgressPolicy mode must be 'enforce' (got {self.mode!r})."
            )

    @classmethod
    def from_env(cls, *, ledger: Optional[EgressLedger] = None) -> "EgressPolicy":
        validate_on_prem_worker_startup(os.environ)
        raw = os.environ.get("GOLIATH_EGRESS_POLICY_MODE", "enforce").strip().lower()
        mode: EgressMode = "report_only" if raw == "report_only" else "enforce"
        return cls(mode=mode, ledger=ledger if ledger is not None else EgressLedger())

    def _evaluate(self, message_kind: str, payload: Mapping[str, Any]) -> str:
        allowed_fields = self.allowed_message_fields.get(message_kind)
        if allowed_fields is None:
            return "disallowed_message_kind"

        for top_key in payload.keys():
            key_s = str(top_key)
            if key_s.lower() in DISALLOWED_NESTED_KEYS:
                return "deny_disallowed_field_name"
            if key_s not in allowed_fields:
                return "disallowed_field"

        if message_kind == "storage_audit":
            obj_key = payload.get("object_key")
            if not isinstance(obj_key, str) or not is_valid_storage_object_key(obj_key):
                return "invalid_storage_object_key"

        for top_key, val in payload.items():
            hit = _scan_value(str(top_key), val)
            if hit is not None:
                return hit

        return "ok"

    def check(
        self,
        message_kind: str,
        payload: Mapping[str, Any],
        *,
        raise_on_block: bool = True,
    ) -> EgressCheckResult:
        """Check one outbound message, append content-free ledger record, and enforce policy."""
        payload_sha = _canonical_payload_sha256(payload)
        rule_hit = self._evaluate(message_kind, payload)
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

        if rule_hit == "ok":
            decision: EgressDecision = "allowed"
            allowed = True
        elif self.mode == "report_only":
            decision = "would_block"
            allowed = True
        else:
            decision = "blocked"
            allowed = False

        self.ledger.append(
            EgressLedgerEntry(
                record_id=str(uuid.uuid4()),
                message_kind=message_kind,
                payload_sha256=payload_sha,
                decision=decision,
                rule_hit=rule_hit,
                policy_mode=self.mode,
                recorded_at_utc=now_iso,
            )
        )

        result = EgressCheckResult(
            allowed=allowed,
            decision=decision,
            rule_hit=rule_hit,
            message_kind=message_kind,
            payload_sha256=payload_sha,
            recorded_at_utc=now_iso,
        )
        if not allowed and raise_on_block:
            raise EgressBlockedError(
                message_kind=message_kind,
                rule_hit=rule_hit,
                payload_sha256=payload_sha,
            )
        return result
