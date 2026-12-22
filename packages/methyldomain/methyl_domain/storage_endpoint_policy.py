"""Storage endpoint hardening policy for QNAP and S3-compatible PHI stores (PR-E).

Enforces:
- Strict TLS-only endpoints (``https://``, verify-full, custom CA bundle by env var name).
- Path-style addressing for QNAP / myQNAPcloud S3-compatible endpoints.
- Least-privilege per-environment credentials referenced by env-var or secret-file name
  ONLY (e.g. ``QNAP_S3_ACCESS_KEY_ID`` / ``QNAP_S3_SECRET_ACCESS_KEY``) — never values
  in repo, config, logs, or Meta.
- Per-study bucket/prefix layout validated against O22 coded-ID rules.
- Fail-closed binding of PHI-class endpoints to GoliathApp's key provider and PR-D
  client-side encryption (``GLTHENC1``).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Optional

from .platform_storage import validate_tls_endpoint_url
from .storage_encryption import StorageKeySession

_ENV_VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
_STUDY_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")

QNAP_VENDORS = frozenset({"qnap", "myqnapcloud"})
DEFAULT_NON_PHI_BUCKET = "goliath-omics"
DEFAULT_PHI_BUCKET = "goliath-omics-phi"


class StorageEndpointPolicyError(ValueError):
    """Base error for storage endpoint policy violations."""


class PhiEndpointEncryptionRequiredError(StorageEndpointPolicyError):
    """Raised when an upload targets a PHI-class endpoint without client-side encryption or key provider."""


class PhiBucketRoutingError(StorageEndpointPolicyError):
    """Raised when PHI samples or non-PHI assets are routed to the wrong bucket class."""


@dataclass(frozen=True)
class CredentialPresenceStatus:
    """Sanitized credential-presence report (contains env-var / file names ONLY, never values)."""

    access_key_env_var: str
    secret_key_env_var: str
    credentials_file_env_var: Optional[str]
    present: bool
    source: Literal["env", "file", "missing"]


@dataclass(frozen=True)
class StorageEndpointConfig:
    """Meta-aligned policy model for an S3-compatible storage endpoint (e.g. QNAP).

    Stores ONLY non-secret metadata and env-var / secret-file NAMES. Never stores
    raw access keys, secret keys, or tokens.
    """

    location_code: str
    vendor: str
    endpoint_url: str
    bucket: str
    region: str = "us-east-1"
    addressing_style: Literal["path", "virtual"] = "path"
    data_classification: Literal["phi", "deidentified", "non_phi"] = "phi"
    require_client_side_encryption: bool = True
    key_provider_ref: Optional[str] = None
    access_key_env_var: str = "QNAP_S3_ACCESS_KEY_ID"
    secret_key_env_var: str = "QNAP_S3_SECRET_ACCESS_KEY"
    credentials_file_env_var: Optional[str] = "QNAP_S3_CREDENTIALS_FILE"
    ca_bundle_env_var: Optional[str] = "QNAP_S3_CA_BUNDLE"
    study_prefix_template: str = "{study_code}/"

    def to_meta_dict(self) -> dict[str, Any]:
        """Serialize non-secret endpoint metadata for ``omics/StorageLocation``."""
        return {
            "location_code": self.location_code,
            "vendor": self.vendor,
            "endpoint": self.endpoint_url,
            "bucket_or_share": self.bucket,
            "region": self.region,
            "addressing_style": self.addressing_style,
            "data_classification": self.data_classification,
            "require_client_side_encryption": self.require_client_side_encryption,
            "key_provider_ref": self.key_provider_ref,
            "access_key_env_var": self.access_key_env_var,
            "secret_key_env_var": self.secret_key_env_var,
            "credentials_file_env_var": self.credentials_file_env_var,
            "ca_bundle_env_var": self.ca_bundle_env_var,
            "study_prefix_template": self.study_prefix_template,
        }


def _validate_env_var_name(name: str, *, label: str) -> str:
    cleaned = str(name or "").strip()
    if not _ENV_VAR_RE.match(cleaned):
        raise StorageEndpointPolicyError(
            f"{label} must be an uppercase environment variable name (never a secret value)"
        )
    return cleaned


def is_qnap_endpoint(*, vendor: Optional[str] = None, endpoint_url: Optional[str] = None) -> bool:
    """Return True when the vendor or hostname identifies a QNAP / myQNAPcloud S3 endpoint."""
    if vendor and str(vendor).strip().lower() in QNAP_VENDORS:
        return True
    if endpoint_url:
        host = str(endpoint_url).strip().lower()
        if "qnap" in host or "myqnapcloud" in host:
            return True
    return False


def validate_endpoint_policy(cfg: StorageEndpointConfig) -> StorageEndpointConfig:
    """Validate TLS-only, path-style (QNAP), env-var-only creds, and PHI encryption binding."""
    if not str(cfg.location_code or "").strip():
        raise StorageEndpointPolicyError("location_code is required")

    url = str(cfg.endpoint_url or "").strip()
    if not url.lower().startswith("https://"):
        raise StorageEndpointPolicyError(
            f"Storage endpoint must use strict TLS (https://), got {url!r}"
        )
    validate_tls_endpoint_url(url, label=f"storage endpoint {cfg.location_code!r}")

    bucket = str(cfg.bucket or "").strip()
    if not _BUCKET_RE.match(bucket):
        raise StorageEndpointPolicyError(f"Invalid S3 bucket name: {bucket!r}")

    if cfg.addressing_style not in ("path", "virtual"):
        raise StorageEndpointPolicyError(
            f"addressing_style must be 'path' or 'virtual', got {cfg.addressing_style!r}"
        )
    if is_qnap_endpoint(vendor=cfg.vendor, endpoint_url=url) and cfg.addressing_style != "path":
        raise StorageEndpointPolicyError(
            f"QNAP S3 endpoint {cfg.location_code!r} requires addressing_style='path'"
        )

    _validate_env_var_name(cfg.access_key_env_var, label="access_key_env_var")
    _validate_env_var_name(cfg.secret_key_env_var, label="secret_key_env_var")
    if cfg.credentials_file_env_var is not None:
        _validate_env_var_name(cfg.credentials_file_env_var, label="credentials_file_env_var")
    if cfg.ca_bundle_env_var is not None:
        _validate_env_var_name(cfg.ca_bundle_env_var, label="ca_bundle_env_var")

    if cfg.data_classification not in ("phi", "deidentified", "non_phi"):
        raise StorageEndpointPolicyError(
            f"Unsupported data_classification: {cfg.data_classification!r}"
        )

    if cfg.data_classification == "phi":
        if not cfg.require_client_side_encryption:
            raise PhiEndpointEncryptionRequiredError(
                f"PHI-class storage endpoint {cfg.location_code!r} must set require_client_side_encryption=True"
            )
        if not str(cfg.key_provider_ref or "").strip():
            raise PhiEndpointEncryptionRequiredError(
                f"PHI-class storage endpoint {cfg.location_code!r} must bind a non-empty key_provider_ref"
            )

    if "{study_code}" not in str(cfg.study_prefix_template or ""):
        raise StorageEndpointPolicyError(
            "study_prefix_template must contain '{study_code}' for per-study prefix isolation"
        )
    if ".." in str(cfg.study_prefix_template):
        raise StorageEndpointPolicyError("study_prefix_template must not contain path traversal '..'")

    return cfg


def study_object_prefix(cfg: StorageEndpointConfig, study_code: str) -> str:
    """Compute and validate the per-study S3 prefix for ``study_code``."""
    validate_endpoint_policy(cfg)
    code = str(study_code or "").strip()
    if not _STUDY_CODE_RE.match(code) or ".." in code or "/" in code or "\\" in code:
        raise StorageEndpointPolicyError(f"Invalid study_code for storage prefix: {code!r}")
    prefix = cfg.study_prefix_template.format(study_code=code).lstrip("/")
    if not prefix.endswith("/"):
        prefix += "/"
    return prefix


def resolve_ca_bundle_path(
    cfg: StorageEndpointConfig,
    *,
    env: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    """Resolve optional custom CA bundle path from ``cfg.ca_bundle_env_var`` or ``GOLIATH_STORAGE_CA_BUNDLE``."""
    source = env if env is not None else os.environ
    raw = ""
    if cfg.ca_bundle_env_var:
        raw = str(source.get(cfg.ca_bundle_env_var) or "").strip()
    if not raw:
        raw = str(source.get("GOLIATH_STORAGE_CA_BUNDLE") or "").strip()
    if not raw:
        return None
    ca_path = Path(raw)
    if not ca_path.is_file():
        raise StorageEndpointPolicyError(
            f"Custom CA bundle file referenced by {cfg.ca_bundle_env_var or 'GOLIATH_STORAGE_CA_BUNDLE'} not found: {raw!r}"
        )
    return str(ca_path)


def _read_credentials_file(path: Path, access_var: str, secret_var: str) -> Optional[tuple[str, str]]:
    if not path.is_file():
        return None
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return None
    if raw.startswith("{"):
        parsed = json.loads(raw)
        ak = str(parsed.get(access_var) or parsed.get("access_key_id") or parsed.get("accessKeyId") or "").strip()
        sk = str(parsed.get(secret_var) or parsed.get("secret_access_key") or parsed.get("secretAccessKey") or "").strip()
        return (ak, sk) if ak and sk else None
    kv: dict[str, str] = {}
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        kv[k.strip()] = v.strip().strip('"').strip("'")
    ak = kv.get(access_var, "").strip()
    sk = kv.get(secret_var, "").strip()
    return (ak, sk) if ak and sk else None


def check_credential_presence_by_name(
    cfg: StorageEndpointConfig,
    *,
    env: Optional[Mapping[str, str]] = None,
) -> CredentialPresenceStatus:
    """Inspect whether configured credentials exist by env-var/file name ONLY (never returns values)."""
    validate_endpoint_policy(cfg)
    source = env if env is not None else os.environ
    ak = str(source.get(cfg.access_key_env_var) or "").strip()
    sk = str(source.get(cfg.secret_key_env_var) or "").strip()
    if ak and sk:
        return CredentialPresenceStatus(
            access_key_env_var=cfg.access_key_env_var,
            secret_key_env_var=cfg.secret_key_env_var,
            credentials_file_env_var=cfg.credentials_file_env_var,
            present=True,
            source="env",
        )
    if cfg.credentials_file_env_var:
        file_raw = str(source.get(cfg.credentials_file_env_var) or "").strip()
        if file_raw and _read_credentials_file(
            Path(file_raw), cfg.access_key_env_var, cfg.secret_key_env_var
        ) is not None:
            return CredentialPresenceStatus(
                access_key_env_var=cfg.access_key_env_var,
                secret_key_env_var=cfg.secret_key_env_var,
                credentials_file_env_var=cfg.credentials_file_env_var,
                present=True,
                source="file",
            )
    return CredentialPresenceStatus(
        access_key_env_var=cfg.access_key_env_var,
        secret_key_env_var=cfg.secret_key_env_var,
        credentials_file_env_var=cfg.credentials_file_env_var,
        present=False,
        source="missing",
    )


def resolve_env_credentials_by_name(
    cfg: StorageEndpointConfig,
    *,
    env: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    """Load credentials in memory from the configured env vars or secret file (never logs values)."""
    validate_endpoint_policy(cfg)
    source = env if env is not None else os.environ
    ak = str(source.get(cfg.access_key_env_var) or "").strip()
    sk = str(source.get(cfg.secret_key_env_var) or "").strip()
    if ak and sk:
        return {
            "authMode": "explicit_keys",
            "accessKeyId": ak,
            "secretAccessKey": sk,
        }
    if cfg.credentials_file_env_var:
        file_raw = str(source.get(cfg.credentials_file_env_var) or "").strip()
        if file_raw:
            pair = _read_credentials_file(
                Path(file_raw), cfg.access_key_env_var, cfg.secret_key_env_var
            )
            if pair is not None:
                return {
                    "authMode": "explicit_keys",
                    "accessKeyId": pair[0],
                    "secretAccessKey": pair[1],
                }
    raise StorageEndpointPolicyError(
        f"Missing credentials for endpoint {cfg.location_code!r}: set env vars "
        f"{cfg.access_key_env_var}/{cfg.secret_key_env_var}"
        + (f" or secret file {cfg.credentials_file_env_var}" if cfg.credentials_file_env_var else "")
    )


def assert_phi_endpoint_encrypted(
    cfg: Optional[StorageEndpointConfig],
    *,
    key_session: Optional[StorageKeySession],
) -> None:
    """Fail closed if uploading to a PHI-class or encryption-required endpoint without an active key session."""
    if cfg is None:
        return
    validate_endpoint_policy(cfg)
    if (cfg.data_classification == "phi" or cfg.require_client_side_encryption) and key_session is None:
        raise PhiEndpointEncryptionRequiredError(
            f"Refusing unencrypted upload to PHI/encryption-required storage endpoint {cfg.location_code!r}; "
            f"an active client-side encryption key session bound to {cfg.key_provider_ref!r} is required"
        )


def assert_bucket_classification_routing(
    cfg: StorageEndpointConfig,
    *,
    payload_class: Literal["phi_sample", "non_phi_asset"],
    real_data: bool = True,
    non_phi_bucket: str = DEFAULT_NON_PHI_BUCKET,
    phi_bucket: str = DEFAULT_PHI_BUCKET,
) -> None:
    """Fail closed if PHI samples target the non-PHI bucket or non-PHI assets target the PHI bucket."""
    validate_endpoint_policy(cfg)
    bucket = cfg.bucket.strip().lower()
    non_phi_name = str(non_phi_bucket).strip().lower()
    phi_name = str(phi_bucket).strip().lower()

    if payload_class == "phi_sample":
        if real_data and (cfg.data_classification != "phi" or bucket == non_phi_name):
            raise PhiBucketRoutingError(
                f"Refusing to route PHI sample payload to non-PHI location {cfg.location_code!r} "
                f"(bucket={cfg.bucket!r}, data_classification={cfg.data_classification!r}); "
                f"use sealed PHI bucket {phi_bucket!r}"
            )
        if real_data and (not cfg.require_client_side_encryption or not str(cfg.key_provider_ref or "").strip()):
            raise PhiEndpointEncryptionRequiredError(
                f"PHI bucket {cfg.bucket!r} must require client-side encryption and bind a key_provider_ref"
            )
        return

    if payload_class == "non_phi_asset":
        if cfg.data_classification == "phi" or bucket == phi_name:
            raise PhiBucketRoutingError(
                f"Refusing to route non-PHI asset (genome/index/deliverable) into sealed PHI location "
                f"{cfg.location_code!r} (bucket={cfg.bucket!r}, data_classification={cfg.data_classification!r}); "
                f"use non-PHI bucket {non_phi_bucket!r}"
            )
        return

    raise StorageEndpointPolicyError(f"Unsupported payload_class: {payload_class!r}")


__all__ = [
    "CredentialPresenceStatus",
    "DEFAULT_NON_PHI_BUCKET",
    "DEFAULT_PHI_BUCKET",
    "PhiBucketRoutingError",
    "PhiEndpointEncryptionRequiredError",
    "QNAP_VENDORS",
    "StorageEndpointConfig",
    "StorageEndpointPolicyError",
    "assert_bucket_classification_routing",
    "assert_phi_endpoint_encrypted",
    "check_credential_presence_by_name",
    "is_qnap_endpoint",
    "resolve_ca_bundle_path",
    "resolve_env_credentials_by_name",
    "study_object_prefix",
    "validate_endpoint_policy",
]
