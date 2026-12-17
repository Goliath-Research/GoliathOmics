"""Resolve storage credential refs (Key Vault / encrypted file) for workers.

Preferred dumb-worker path: concrete credentials arrive in task JSON over the
gateway TLS channel. When ``contentHash`` / ``credentialName`` are present,
workers refresh a **node-local** Fernet cache under ``/var/lib/methyl`` (never
shared ``/work``). Azure Key Vault remains an optional escape hatch.
"""

from __future__ import annotations

import base64
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, FrozenSet, Iterable, Mapping, Optional, Tuple

from .coded_ids import validate_storage_object_key

logger = logging.getLogger(__name__)


class StorageGrantError(RuntimeError):
    """Base error for platform-brokered short-lived storage grants (HIPAA S3 / G2)."""


class StorageGrantRequiredError(StorageGrantError):
    """Raised when authMode='credential_ref' is used without an active G2 grant broker."""


class StorageGrantExpiredError(StorageGrantError):
    """Raised when a short-lived storage grant is used at or after its expiry."""


class StorageGrantScopeError(StorageGrantError):
    """Raised when a short-lived storage grant is used outside its allowed UUID object keys."""


@dataclass(frozen=True)
class ScopedStorageGrant:
    """In-memory short-lived storage grant issued by GoliathApp G2 (HIPAA S3).

    Scoped strictly to the task's UUID object keys and bounded by ``expires_at_utc``.
    Never written to disk or to the node-local credential cache.
    """

    storage_endpoint_name: str
    provider: str
    bucket_or_container: str
    object_prefix: str
    allowed_object_keys: FrozenSet[str]
    credentials: Mapping[str, Any]
    expires_at_utc: datetime
    correlation_id: str
    audit_id: Optional[int] = None
    lease_duration_seconds: int = 300

    def is_expired(self, *, now: Optional[datetime] = None) -> bool:
        check_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        exp = self.expires_at_utc
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        return check_now >= exp.astimezone(timezone.utc)

    def assert_usable_for_key(
        self,
        object_key: str,
        *,
        now: Optional[datetime] = None,
    ) -> str:
        """Validate expiry and strict UUID key scope before any transfer."""
        if self.is_expired(now=now):
            raise StorageGrantExpiredError(
                f"Short-lived storage grant for endpoint {self.storage_endpoint_name!r} "
                f"expired at {self.expires_at_utc.isoformat()}"
            )
        normalized = str(object_key).lstrip("/")
        validated = validate_storage_object_key(normalized)
        if not self.allowed_object_keys or validated not in self.allowed_object_keys:
            raise StorageGrantScopeError(
                f"Object key {validated!r} is outside scoped grant keys for endpoint "
                f"{self.storage_endpoint_name!r}"
            )
        prefix = self.object_prefix.lstrip("/")
        if prefix and not validated.startswith(prefix):
            raise StorageGrantScopeError(
                f"Object key {validated!r} is outside grant prefix {prefix!r}"
            )
        return validated

    def materialize_credentials(self) -> dict[str, Any]:
        """Materialize grant credentials into a concrete boto3/Azure mapping in memory."""
        raw = dict(self.credentials)
        if raw.get("authMode"):
            return raw
        if "access_key_id" in raw or "accessKeyId" in raw:
            return {
                "authMode": "explicit_keys",
                "accessKeyId": str(raw.get("accessKeyId") or raw.get("access_key_id") or ""),
                "secretAccessKey": str(
                    raw.get("secretAccessKey") or raw.get("secret_access_key") or ""
                ),
                "sessionToken": raw.get("sessionToken") or raw.get("session_token"),
            }
        if "sasToken" in raw or "sas_token" in raw:
            return {
                "authMode": "sas_token",
                "sasToken": str(raw.get("sasToken") or raw.get("sas_token") or ""),
            }
        if "connectionString" in raw or "connection_string" in raw:
            return {
                "authMode": "connection_string",
                "connectionString": str(
                    raw.get("connectionString") or raw.get("connection_string") or ""
                ),
            }
        if "accountKey" in raw or "account_key" in raw:
            return {
                "authMode": "account_key",
                "accountKey": str(raw.get("accountKey") or raw.get("account_key") or ""),
            }
        raise StorageGrantError(
            f"Unsupported short-lived credential payload from G2 for endpoint {self.storage_endpoint_name!r}"
        )


def request_short_lived_storage_grant(
    client: Any,
    *,
    worker_id: int,
    identity_token: str,
    storage_endpoint_name: str,
    node_execution_id: int,
    allowed_object_keys: Iterable[str],
    now: Optional[datetime] = None,
) -> ScopedStorageGrant:
    """Request a short-lived, task-scoped grant via GoliathApp G2 (POST /v1/workers/storage/credentials).

    Every key in ``allowed_object_keys`` must be a valid UUID v4 object key (O8/S3).
    """
    keys = frozenset(validate_storage_object_key(str(k).lstrip("/")) for k in allowed_object_keys)
    if not keys:
        raise StorageGrantScopeError("Short-lived storage grant requires at least one UUID object key")
    endpoint = str(storage_endpoint_name).strip()
    if not endpoint:
        raise StorageGrantRequiredError("storage_endpoint_name is required for G2 grant issuance")
    if node_execution_id <= 0:
        raise StorageGrantRequiredError("Active node_execution_id is required for G2 grant issuance")

    issued_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    resp = client.request_storage_credentials(
        worker_id=worker_id,
        identity_token=identity_token,
        storage_endpoint_name=endpoint,
        node_execution_id=node_execution_id,
    )
    creds = resp.get("credentials")
    if not isinstance(creds, Mapping):
        raise StorageGrantError("G2 credential response missing 'credentials' mapping")
    lease_secs = max(1, int(resp.get("lease_duration_seconds") or 300))
    if resp.get("expires_at_utc"):
        raw_exp = str(resp["expires_at_utc"]).strip()
        if raw_exp.endswith("Z"):
            raw_exp = raw_exp[:-1] + "+00:00"
        expires_at = datetime.fromisoformat(raw_exp)
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        expires_at = expires_at.astimezone(timezone.utc)
    else:
        expires_at = issued_at + timedelta(seconds=lease_secs)

    prefix = str(resp.get("object_prefix") or "").lstrip("/")
    if prefix:
        for k in keys:
            if not k.startswith(prefix):
                raise StorageGrantScopeError(
                    f"Requested key {k!r} is outside G2 endpoint prefix {prefix!r}"
                )

    return ScopedStorageGrant(
        storage_endpoint_name=str(resp.get("storage_endpoint_name") or endpoint),
        provider=str(resp.get("provider") or "s3"),
        bucket_or_container=str(resp.get("bucket_or_container") or ""),
        object_prefix=prefix,
        allowed_object_keys=keys,
        credentials=dict(creds),
        expires_at_utc=expires_at,
        correlation_id=str(resp.get("correlation_id") or ""),
        audit_id=int(resp["audit_id"]) if resp.get("audit_id") is not None else None,
        lease_duration_seconds=lease_secs,
    )

DEFAULT_NODE_CACHE_DIR = Path(
    os.environ.get(
        "METHYL_STORAGE_CRED_CACHE_DIR",
        "/var/lib/methyl/storage-credentials",
    )
)
DEFAULT_NODE_KEY_PATH = Path(
    os.environ.get(
        "METHYL_STORAGE_CREDENTIAL_KEY_FILE",
        "/etc/methyl/storage-credential.key",
    )
)


def _fernet_key_from_password(password: Optional[str] = None) -> bytes:
    from cryptography.fernet import Fernet  # noqa: F401 — ensure installed
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    if password is None:
        password = os.environ.get("METHYL_STORAGE_CREDENTIAL_PASSWORD", "")
        if not password:
            salt = str(Path.home()).encode()
        else:
            salt = password.encode()
    else:
        salt = password.encode()
    salt_bytes = salt[:16].ljust(16, b"0")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt_bytes,
        iterations=100000,
    )
    key = kdf.derive(b"methyl_storage_secret")
    return base64.urlsafe_b64encode(key)


def read_encrypted_secret_file(path: Path, *, password: Optional[str] = None) -> str:
    from cryptography.fernet import Fernet

    data = path.read_bytes()
    # Support JSON wrapper {"value": "..."} encrypted as whole file of ciphertext
    f = Fernet(_fernet_key_from_password(password))
    plain = f.decrypt(data).decode("utf-8")
    # Allow JSON object with nested fields for multi-field secrets
    try:
        parsed = json.loads(plain)
        if isinstance(parsed, dict) and "value" in parsed and len(parsed) == 1:
            return str(parsed["value"])
        if isinstance(parsed, dict):
            return plain  # multi-field JSON string for caller to parse
        return plain
    except json.JSONDecodeError:
        return plain


def write_encrypted_secret_file(
    path: Path,
    value: str,
    *,
    password: Optional[str] = None,
) -> None:
    from cryptography.fernet import Fernet

    path.parent.mkdir(parents=True, exist_ok=True)
    f = Fernet(_fernet_key_from_password(password))
    path.write_bytes(f.encrypt(value.encode("utf-8")))
    os.chmod(path, 0o600)


def read_key_vault_secret(vault_url: str, secret_name: str) -> str:
    from azure.identity import DefaultAzureCredential
    from azure.keyvault.secrets import SecretClient

    client = SecretClient(vault_url=vault_url, credential=DefaultAzureCredential())
    secret = client.get_secret(secret_name)
    if secret.value is None:
        raise RuntimeError(f"Key Vault secret {secret_name!r} at {vault_url} has no value")
    return secret.value


def _node_cache_password() -> Optional[str]:
    """Wrap key for node-local Fernet cache (host file or env)."""
    key_path = DEFAULT_NODE_KEY_PATH
    if key_path.is_file():
        return key_path.read_text(encoding="utf-8").strip()
    return os.environ.get("METHYL_STORAGE_CREDENTIAL_PASSWORD") or None


def _cache_file_for(credential_name: str, cache_dir: Path) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-._" else "_" for ch in credential_name)
    return cache_dir / f"{safe}.encrypted"


def read_node_credential_cache(
    credential_name: str,
    *,
    cache_dir: Optional[Path] = None,
) -> Optional[Tuple[str, dict[str, Any]]]:
    """
    Return ``(content_hash, credentials_dict)`` from node-local cache, or None.
    """
    cache_dir = cache_dir or DEFAULT_NODE_CACHE_DIR
    path = _cache_file_for(credential_name, cache_dir)
    meta_path = path.with_suffix(".hash")
    if not path.is_file() or not meta_path.is_file():
        return None
    try:
        content_hash = meta_path.read_text(encoding="utf-8").strip()
        raw = read_encrypted_secret_file(path, password=_node_cache_password())
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return None
        return content_hash, parsed
    except Exception as exc:  # noqa: BLE001 — treat corrupt cache as miss
        logger.warning("Ignoring corrupt storage credential cache %s: %s", path, exc)
        return None


def write_node_credential_cache(
    credential_name: str,
    content_hash: str,
    credentials: Mapping[str, Any],
    *,
    cache_dir: Optional[Path] = None,
) -> Path:
    """
    Persist credentials under a node-local directory (never under ``/work``).

    Raises if ``cache_dir`` resolves under a shared work root.
    """
    cache_dir = Path(cache_dir or DEFAULT_NODE_CACHE_DIR)
    resolved = cache_dir.resolve()
    work_root = Path(os.environ.get("METHYL_WORK_ROOT", "/work")).resolve()
    try:
        resolved.relative_to(work_root)
        raise RuntimeError(
            f"Refusing to write storage credential cache under shared work root "
            f"{work_root}; use node-local path (got {resolved})"
        )
    except ValueError:
        pass  # not under /work — ok

    path = _cache_file_for(credential_name, cache_dir)
    # Strip change-token fields from encrypted body (payload is auth fields only)
    body = {
        k: v
        for k, v in credentials.items()
        if k
        not in (
            "credentialName",
            "credentialVersion",
            "contentHash",
            "content_hash",
        )
    }
    write_encrypted_secret_file(
        path, json.dumps(body, sort_keys=True), password=_node_cache_password()
    )
    meta = path.with_suffix(".hash")
    meta.write_text(str(content_hash).strip() + "\n", encoding="utf-8")
    os.chmod(meta, 0o600)
    return path


def apply_node_credential_cache(
    credentials: Mapping[str, Any],
    *,
    cache_dir: Optional[Path] = None,
) -> Mapping[str, Any]:
    """
    Compare task ``contentHash`` to node-local cache and refresh when changed.

    HIPAA S3: ``authMode='credential_ref'`` short-lived grants are NEVER cached on disk.
    """
    if str(credentials.get("authMode") or "") == "credential_ref":
        return credentials
    name = credentials.get("credentialName") or credentials.get("credential_name")
    content_hash = credentials.get("contentHash") or credentials.get("content_hash")
    if not name or not content_hash:
        return credentials

    cache_dir = cache_dir or DEFAULT_NODE_CACHE_DIR
    cached = read_node_credential_cache(str(name), cache_dir=cache_dir)
    if cached is None or cached[0] != str(content_hash).strip():
        try:
            write_node_credential_cache(
                str(name), str(content_hash), credentials, cache_dir=cache_dir
            )
            logger.info(
                "Updated node-local storage credential cache for %s (hash=%s)",
                name,
                content_hash,
            )
        except Exception as exc:  # noqa: BLE001 — transfers still use payload
            logger.warning(
                "Could not write node-local credential cache for %s: %s", name, exc
            )
        return credentials
    # Hash matches — prefer payload (may include fresh non-secret fields)
    return credentials


def resolve_secret_payload(
    credentials: Mapping[str, Any],
    *,
    grant: Optional[ScopedStorageGrant] = None,
    grant_broker: Optional[Callable[[str, Optional[str]], ScopedStorageGrant]] = None,
    object_key: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Mapping[str, Any]:
    """
    Expand vault / encrypted_file / credential_ref refs into concrete auth fields.

    Returns a new mapping suitable for building boto3 / Azure clients.
    Passes through partner-owned explicit_keys / account_key / connection_string / ambient modes.
    For ``authMode='credential_ref'`` (HIPAA S3 / G2), requires an active, unexpired
    ``ScopedStorageGrant`` (or ``grant_broker``) scoped to the task's UUID object key(s)
    and fails closed otherwise.
    """
    credentials = apply_node_credential_cache(credentials)
    auth = str(credentials.get("authMode") or "")
    if auth == "credential_ref":
        endpoint_name = str(
            credentials.get("storageEndpointName")
            or credentials.get("storage_endpoint_name")
            or credentials.get("credentialName")
            or credentials.get("storageLocationRef")
            or ""
        ).strip()
        active_grant = grant
        if active_grant is None and grant_broker is not None:
            active_grant = grant_broker(endpoint_name, object_key)
        if active_grant is None:
            raise StorageGrantRequiredError(
                "Storage location uses authMode='credential_ref' and requires a short-lived "
                "grant from GoliathApp G2 (POST /v1/workers/storage/credentials); "
                "no grant or grant_broker was provided."
            )
        if object_key is not None:
            active_grant.assert_usable_for_key(object_key, now=now)
        elif active_grant.is_expired(now=now):
            raise StorageGrantExpiredError(
                f"Short-lived storage grant for endpoint {active_grant.storage_endpoint_name!r} "
                f"expired at {active_grant.expires_at_utc.isoformat()}"
            )
        return active_grant.materialize_credentials()
    if auth == "azure_key_vault":
        vault_url = credentials.get("vaultUrl") or credentials.get("azure_key_vault_url")
        secret_name = credentials.get("secretName") or credentials.get("azure_secret_name")
        if not vault_url or not secret_name:
            raise RuntimeError(
                "azure_key_vault credentials require vaultUrl and secretName"
            )
        raw = read_key_vault_secret(str(vault_url), str(secret_name))
        return _payload_from_vault_or_file_value(raw, credentials)
    if auth == "encrypted_file":
        path = credentials.get("path") or credentials.get("encrypted_file_path")
        if not path:
            raise RuntimeError("encrypted_file credentials require path")
        raw = read_encrypted_secret_file(Path(str(path)).expanduser())
        return _payload_from_vault_or_file_value(raw, credentials)
    return credentials


def _payload_from_vault_or_file_value(
    raw: str, credentials: Mapping[str, Any]
) -> dict[str, Any]:
    """
    Interpret secret value as JSON auth payload or a single secret string.

    JSON examples:
      {"authMode":"explicit_keys","accessKeyId":"...","secretAccessKey":"..."}
      {"authMode":"account_key","accountKey":"..."}
      {"authMode":"connection_string","connectionString":"..."}
    """
    target = credentials.get("materializeAs") or credentials.get("secretKind")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, dict) and parsed.get("authMode"):
        return dict(parsed)
    # Single string secret — materialize into requested shape
    if target == "account_key" or credentials.get("providerHint") == "azure_blob":
        return {"authMode": "account_key", "accountKey": raw}
    if target == "connection_string":
        return {"authMode": "connection_string", "connectionString": raw}
    # Azure connection strings often contain "https://host:port" — detect before
    # any accessKeyId:secretAccessKey colon split (otherwise first ":" wins).
    if _looks_like_azure_connection_string(raw):
        return {"authMode": "connection_string", "connectionString": raw}
    # S3 access key pair encoded as "accessKeyId:secretAccessKey"
    if target in (None, "explicit_keys", "s3") and _looks_like_s3_access_key_pair(raw):
        access, _, secret = raw.partition(":")
        return {
            "authMode": "explicit_keys",
            "accessKeyId": access,
            "secretAccessKey": secret,
        }
    if target == "explicit_keys":
        raise RuntimeError(
            "Key Vault/encrypted secret for explicit_keys must be JSON or "
            "accessKeyId:secretAccessKey"
        )
    raise RuntimeError(
        "Unable to interpret vault/encrypted secret; store JSON with authMode "
        "or accessKeyId:secretAccessKey / account key / connection string"
    )


def _looks_like_azure_connection_string(raw: str) -> bool:
    """True when a non-JSON secret is an Azure Storage connection string."""
    markers = (
        "AccountKey=",
        "AccountName=",
        "BlobEndpoint=",
        "DefaultEndpointsProtocol=",
        "SharedAccessSignature=",
        "EndpointSuffix=",
    )
    return any(marker in raw for marker in markers)


def _looks_like_s3_access_key_pair(raw: str) -> bool:
    """True for ``accessKeyId:secretAccessKey`` (not key=value / URL forms)."""
    if ":" not in raw or "=" in raw.split(":", 1)[0]:
        return False
    access, _, secret = raw.partition(":")
    if not access or not secret:
        return False
    # Reject URL-like left sides (e.g. "https")
    if access.lower() in ("http", "https") or access.endswith("/"):
        return False
    return True
