"""High-performance S3 / Azure Blob transfers with SHA-256 integrity, object lock, and scoped grants."""

from __future__ import annotations

import base64
import hashlib
import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, List, Mapping, Optional, Sequence

from methyl_domain.platform_storage import normalize_s3_endpoint_url, validate_tls_endpoint_url
from methyl_domain.storage_secrets import ScopedStorageGrant, resolve_secret_payload
from methyl_domain.storage_transfer_config import (
    StorageTransferStepConfig,
    transfer_config_from_mapping,
)

logger = logging.getLogger(__name__)

_MIB = 1024 * 1024
ALLOWED_OBJECT_LOCK_MODES = frozenset({"GOVERNANCE", "COMPLIANCE"})


@dataclass(frozen=True)
class TransferSettings:
    max_concurrency: Optional[int] = None
    multipart_threshold_mb: Optional[int] = None
    multipart_chunksize_mb: Optional[int] = None
    max_attempts: Optional[int] = None
    mtime_tolerance_s: float = 1.0

    @classmethod
    def from_config(
        cls, cfg: StorageTransferStepConfig | Mapping[str, Any] | None
    ) -> TransferSettings:
        model = transfer_config_from_mapping(cfg)
        return cls(
            max_concurrency=model.max_concurrency,
            multipart_threshold_mb=model.multipart_threshold_mb,
            multipart_chunksize_mb=model.multipart_chunksize_mb,
            max_attempts=model.max_attempts,
            mtime_tolerance_s=(
                float(model.mtime_tolerance_s)
                if model.mtime_tolerance_s is not None
                else 1.0
            ),
        )


def file_sha256_hex(path: Path) -> str:
    """Compute lowercase SHA-256 hex digest of ``path`` by streaming 1 MiB chunks (HIPAA S5)."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_MIB), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_sha256_b64(path: Path) -> str:
    """Compute base64-encoded SHA-256 digest of ``path`` for S3 ChecksumSHA256 headers."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_MIB), b""):
            digest.update(chunk)
    return base64.b64encode(digest.digest()).decode("ascii")


def verify_local_file_sha256(path: Path, expected_sha256_hex: str) -> bool:
    """Return True iff ``path``'s streaming SHA-256 matches ``expected_sha256_hex``."""
    return file_sha256_hex(path) == str(expected_sha256_hex).strip().lower()


def _s3_transfer_config(settings: TransferSettings):
    from boto3.s3.transfer import TransferConfig

    kwargs: dict[str, Any] = {}
    if settings.max_concurrency is not None:
        kwargs["max_concurrency"] = settings.max_concurrency
    if settings.multipart_threshold_mb is not None:
        kwargs["multipart_threshold"] = settings.multipart_threshold_mb * _MIB
    if settings.multipart_chunksize_mb is not None:
        kwargs["multipart_chunksize"] = settings.multipart_chunksize_mb * _MIB
    return TransferConfig(**kwargs) if kwargs else TransferConfig()


def _botocore_config(settings: TransferSettings, *, addressing_style: str | None = None):
    from botocore.config import Config

    retries: dict[str, Any] = {"mode": "adaptive"}
    if settings.max_attempts is not None:
        retries["max_attempts"] = settings.max_attempts
    kwargs: dict[str, Any] = {"retries": retries}
    if addressing_style is not None:
        style = str(addressing_style).strip().lower()
        if style not in ("path", "virtual", "auto"):
            raise ValueError(f"Unsupported S3 addressing_style: {addressing_style!r}")
        kwargs["s3"] = {"addressing_style": style}
    return Config(**kwargs)


def _resolve_storage_verify(ca_bundle: str | Path | None = None) -> bool | str:
    """Return boto3/Azure TLS verification setting (never False)."""
    raw = (
        str(ca_bundle).strip()
        if ca_bundle is not None
        else os.environ.get("GOLIATH_STORAGE_CA_BUNDLE", "").strip()
    )
    if not raw:
        return True
    path = Path(raw)
    if not path.is_file():
        raise ValueError(f"Storage CA bundle file not found: {raw!r}")
    return str(path)


def _validate_azure_connection_string_tls(connection_string: str) -> None:
    parts: dict[str, str] = {}
    for segment in connection_string.split(";"):
        if "=" not in segment:
            continue
        key, val = segment.split("=", 1)
        parts[key.strip().lower()] = val.strip()
    proto = parts.get("defaultendpointsprotocol", "").lower()
    if proto and proto != "https":
        raise ValueError(
            f"Refusing non-HTTPS Azure storage connection string (DefaultEndpointsProtocol={proto!r})"
        )
    blob_endpoint = parts.get("blobendpoint", "")
    if blob_endpoint:
        validate_tls_endpoint_url(blob_endpoint, label="Azure Blob endpoint")


def build_s3_client(
    *,
    credentials: Mapping[str, Any],
    region: str | None = None,
    endpoint_url: str | None = None,
    settings: TransferSettings | None = None,
    ca_bundle: str | Path | None = None,
    addressing_style: str | None = None,
    grant: Optional[ScopedStorageGrant] = None,
    grant_broker: Optional[Callable[[str, Optional[str]], ScopedStorageGrant]] = None,
    object_key: Optional[str] = None,
    now: Optional[datetime] = None,
):
    try:
        import boto3
    except ImportError as exc:
        raise RuntimeError(
            "boto3 is required for s3 transfers; install methyl-worker cloud deps"
        ) from exc

    settings = settings or TransferSettings()
    resolved = resolve_secret_payload(
        dict(credentials),
        grant=grant,
        grant_broker=grant_broker,
        object_key=object_key,
        now=now,
    )
    verify = _resolve_storage_verify(ca_bundle)
    eff_style = addressing_style
    if eff_style is None and endpoint_url:
        ep_lower = str(endpoint_url).lower()
        if "qnap" in ep_lower or "myqnapcloud" in ep_lower:
            eff_style = "path"
    client_kwargs: dict[str, Any] = {
        "config": _botocore_config(settings, addressing_style=eff_style),
        "verify": verify,
    }
    if endpoint_url:
        client_kwargs["endpoint_url"] = normalize_s3_endpoint_url(endpoint_url)
    if region:
        client_kwargs["region_name"] = region
    auth = str(resolved.get("authMode") or "")
    if auth == "explicit_keys":
        token = resolved.get("sessionToken")
        if hasattr(token, "get_secret_value"):
            token = token.get_secret_value()
        secret = resolved.get("secretAccessKey")
        if hasattr(secret, "get_secret_value"):
            secret = secret.get_secret_value()
        return boto3.client(
            "s3",
            aws_access_key_id=resolved["accessKeyId"],
            aws_secret_access_key=secret,
            aws_session_token=token,
            **client_kwargs,
        )
    if auth in ("instance_profile", ""):
        return boto3.client("s3", **client_kwargs)
    raise RuntimeError(f"Unsupported S3 authMode after resolve: {auth!r}")


def build_azure_blob_service(
    *,
    account: str,
    credentials: Mapping[str, Any],
    settings: TransferSettings | None = None,
    ca_bundle: str | Path | None = None,
    grant: Optional[ScopedStorageGrant] = None,
    grant_broker: Optional[Callable[[str, Optional[str]], ScopedStorageGrant]] = None,
    object_key: Optional[str] = None,
    now: Optional[datetime] = None,
):
    try:
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import BlobServiceClient
    except ImportError as exc:
        raise RuntimeError(
            "azure-identity and azure-storage-blob are required for azure_blob"
        ) from exc

    settings = settings or TransferSettings()
    resolved = resolve_secret_payload(
        dict(credentials),
        grant=grant,
        grant_broker=grant_broker,
        object_key=object_key,
        now=now,
    )
    verify = _resolve_storage_verify(ca_bundle)
    auth = str(resolved.get("authMode") or "")

    if auth == "connection_string":
        cs = resolved.get("connectionString")
        if hasattr(cs, "get_secret_value"):
            cs = cs.get_secret_value()
        _validate_azure_connection_string_tls(str(cs))
        return BlobServiceClient.from_connection_string(cs, connection_verify=verify)
    if auth == "account_key":
        key = resolved.get("accountKey")
        if hasattr(key, "get_secret_value"):
            key = key.get_secret_value()
        account_url = validate_tls_endpoint_url(
            f"https://{account}.blob.core.windows.net", label="Azure Blob endpoint"
        )
        return BlobServiceClient(account_url, credential=key, connection_verify=verify)
    if auth == "sas_token":
        sas = resolved.get("sasToken")
        if hasattr(sas, "get_secret_value"):
            sas = sas.get_secret_value()
        account_url = validate_tls_endpoint_url(
            f"https://{account}.blob.core.windows.net", label="Azure Blob endpoint"
        )
        return BlobServiceClient(account_url, credential=str(sas), connection_verify=verify)
    if auth == "default_credential":
        account_url = validate_tls_endpoint_url(
            f"https://{account}.blob.core.windows.net", label="Azure Blob endpoint"
        )
        return BlobServiceClient(
            account_url, credential=DefaultAzureCredential(), connection_verify=verify
        )
    raise RuntimeError(f"Unsupported Azure authMode after resolve: {auth!r}")


def download_to_path_safe(
    download_fn: Callable[[Path], None],
    target: Path,
) -> None:
    """Write via ``*.partial`` then atomic replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    if partial.exists():
        partial.unlink()
    try:
        download_fn(partial)
        os.replace(partial, target)
    except Exception:
        if partial.exists():
            try:
                partial.unlink()
            except OSError:
                pass
        raise


def s3_download_file(
    client: Any,
    *,
    bucket: str,
    key: str,
    target: Path,
    settings: TransferSettings | None = None,
    grant: Optional[ScopedStorageGrant] = None,
    now: Optional[datetime] = None,
) -> None:
    if grant is not None:
        grant.assert_usable_for_key(key, now=now)
    settings = settings or TransferSettings()
    config = _s3_transfer_config(settings)

    def _do(partial: Path) -> None:
        client.download_file(bucket, key, str(partial), Config=config)

    download_to_path_safe(_do, target)


def s3_upload_file(
    client: Any,
    *,
    bucket: str,
    key: str,
    local: Path,
    settings: TransferSettings | None = None,
    extra_args: Mapping[str, Any] | None = None,
    supports_object_lock: bool = False,
    object_lock_mode: Optional[str] = None,
    locked_until_utc: Optional[datetime] = None,
    grant: Optional[ScopedStorageGrant] = None,
    now: Optional[datetime] = None,
) -> str:
    """Upload ``local`` to S3 using SHA-256 metadata/checksum and optional Object Lock (S5/S3).

    Supports multipart upload for large FASTQs via ``TransferSettings``. Returns the
    lowercase SHA-256 hex digest of ``local``.
    """
    if grant is not None:
        grant.assert_usable_for_key(key, now=now)
    settings = settings or TransferSettings()
    config = _s3_transfer_config(settings)
    sha256_hex = file_sha256_hex(local)

    merged_extra: dict[str, Any] = dict(extra_args) if extra_args else {}
    meta = dict(merged_extra.get("Metadata") or {})
    meta.setdefault("content-sha256", sha256_hex)
    meta.setdefault("format-version", "1")
    merged_extra["Metadata"] = meta
    merged_extra.setdefault("ChecksumAlgorithm", "SHA256")

    if supports_object_lock and locked_until_utc is not None:
        mode = str(object_lock_mode or "GOVERNANCE").upper()
        if mode not in ALLOWED_OBJECT_LOCK_MODES:
            raise ValueError(
                f"object_lock_mode must be one of {sorted(ALLOWED_OBJECT_LOCK_MODES)}, got {mode!r}"
            )
        retain_until = locked_until_utc
        if retain_until.tzinfo is None:
            retain_until = retain_until.replace(tzinfo=timezone.utc)
        merged_extra["ObjectLockMode"] = mode
        merged_extra["ObjectLockRetainUntilDate"] = retain_until.astimezone(timezone.utc)

    client.upload_file(
        str(local),
        bucket,
        key,
        ExtraArgs=merged_extra,
        Config=config,
    )
    return sha256_hex


def should_skip_s3_upload(
    client: Any,
    *,
    bucket: str,
    key: str,
    local: Path,
    local_sha256: str | None = None,
) -> bool:
    """Skip only when remote size AND SHA-256 digest match (HIPAA S5; MD5/ETag never trusted)."""
    try:
        head = client.head_object(Bucket=bucket, Key=key)
    except Exception:
        return False
    if int(head["ContentLength"]) != local.stat().st_size:
        return False

    sha_hex = local_sha256.lower() if local_sha256 is not None else file_sha256_hex(local)

    checksum = head.get("ChecksumSHA256")
    if checksum:
        local_b64 = base64.b64encode(bytes.fromhex(sha_hex)).decode("ascii")
        return str(checksum).rstrip("=") == local_b64.rstrip("=")

    meta = head.get("Metadata") or {}
    remote_sha = meta.get("content-sha256") or meta.get("sha256")
    if remote_sha:
        return str(remote_sha).strip().lower() == sha_hex

    # MD5/ETag or size-only match is never sufficient under S5.
    return False


def should_skip_azure_upload(
    blob_client: Any,
    local: Path,
    local_sha256: str | None = None,
) -> bool:
    """Skip only when remote blob size AND SHA-256 metadata match (HIPAA S5)."""
    try:
        props = blob_client.get_blob_properties()
    except Exception:
        return False
    if int(props.size) != local.stat().st_size:
        return False
    meta = getattr(props, "metadata", None) or {}
    remote_sha = meta.get("content-sha256") or meta.get("sha256")
    if not remote_sha:
        return False
    sha_hex = local_sha256.lower() if local_sha256 is not None else file_sha256_hex(local)
    return str(remote_sha).strip().lower() == sha_hex


def azure_download_blob(
    blob_client: Any,
    target: Path,
    *,
    settings: TransferSettings | None = None,
    grant: Optional[ScopedStorageGrant] = None,
    object_key: Optional[str] = None,
    now: Optional[datetime] = None,
) -> None:
    if grant is not None and object_key is not None:
        grant.assert_usable_for_key(object_key, now=now)
    settings = settings or TransferSettings()
    max_concurrency = settings.max_concurrency

    def _do(partial: Path) -> None:
        kwargs: dict[str, Any] = {}
        if max_concurrency is not None:
            kwargs["max_concurrency"] = max_concurrency
        downloader = blob_client.download_blob(**kwargs)
        with open(partial, "wb") as handle:
            downloader.readinto(handle)

    download_to_path_safe(_do, target)


def azure_upload_blob(
    blob_client: Any,
    local: Path,
    *,
    settings: TransferSettings | None = None,
    metadata: Mapping[str, str] | None = None,
    supports_object_lock: bool = False,
    locked_until_utc: Optional[datetime] = None,
    immutability_mode: str = "Unlocked",
    grant: Optional[ScopedStorageGrant] = None,
    object_key: Optional[str] = None,
    now: Optional[datetime] = None,
) -> str:
    """Upload ``local`` to Azure Blob with SHA-256 metadata and optional immutable retention (S5)."""
    if grant is not None and object_key is not None:
        grant.assert_usable_for_key(object_key, now=now)
    settings = settings or TransferSettings()
    sha256_hex = file_sha256_hex(local)
    meta = dict(metadata) if metadata is not None else {
        "content-sha256": sha256_hex,
        "format-version": "1",
    }
    meta.setdefault("content-sha256", sha256_hex)
    meta.setdefault("format-version", "1")

    kwargs: dict[str, Any] = {"overwrite": True, "metadata": meta}
    if settings.max_concurrency is not None:
        kwargs["max_concurrency"] = settings.max_concurrency
    if supports_object_lock and locked_until_utc is not None:
        retain_until = locked_until_utc
        if retain_until.tzinfo is None:
            retain_until = retain_until.replace(tzinfo=timezone.utc)
        kwargs["immutability_policy"] = {
            "expiry_time": retain_until.astimezone(timezone.utc),
            "policy_mode": immutability_mode,
        }
    with open(local, "rb") as handle:
        blob_client.upload_blob(handle, **kwargs)
    return sha256_hex


def should_skip_download(
    local: Path,
    remote_size: int,
    remote_mtime: float,
    *,
    mtime_tolerance_s: float = 1.0,
) -> bool:
    if not local.is_file():
        return False
    stat = local.stat()
    if stat.st_size != remote_size:
        return False
    return abs(stat.st_mtime - remote_mtime) <= mtime_tolerance_s


def run_parallel(
    items: Sequence[Any],
    worker: Callable[[Any], Any],
    *,
    max_workers: Optional[int],
) -> List[Any]:
    """Run ``worker`` over ``items`` with a bounded thread pool (or serially)."""
    if not items:
        return []
    workers = max_workers if max_workers and max_workers > 1 else 1
    if workers == 1 or len(items) == 1:
        return [worker(item) for item in items]
    results: List[Any] = [None] * len(items)
    with ThreadPoolExecutor(max_workers=min(workers, len(items))) as pool:
        futures = {pool.submit(worker, item): idx for idx, item in enumerate(items)}
        for fut in as_completed(futures):
            idx = futures[fut]
            results[idx] = fut.result()
    return results


def credentials_mapping(model: Any) -> dict[str, Any]:
    """Dump a Pydantic credentials model (or dict) to a plain mapping."""
    if model is None:
        return {}
    if isinstance(model, Mapping):
        return dict(model)
    if hasattr(model, "model_dump"):
        from methyl_domain.fastq_storage import reveal_secrets

        return reveal_secrets(model.model_dump(mode="python"))
    return dict(model)
