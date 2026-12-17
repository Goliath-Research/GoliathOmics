"""Download per-sample FASTQ folders from structured file, S3, or Azure Blob sources.

Supports HIPAA S3 short-lived task-scoped grants via GoliathApp G2
(``authMode = "credential_ref"``), Option 1 partner storage credentials, mandatory
storage access audit reporting, and HIPAA S4 streaming AES-256-GCM decryption with
lease-bound G3 keys (plaintext never written to ``/work``).
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, List, Mapping, Optional, Sequence

from methyl_domain.coded_ids import is_valid_storage_object_key
from methyl_domain.fastq_storage import (
    AzureFastqSource,
    FastqSourceLocation,
    FileFastqSource,
    S3FastqSource,
    resolve_file_local_root,
)
from methyl_domain.storage_encryption import (
    DEFAULT_CHUNK_SIZE,
    LeaseBoundStorageKeySession,
    RawReadFetchProvenance,
    StorageKeyProviderRequiredError,
    StorageKeySession,
    TempDecryptedReadContext,
    assert_not_on_shared_work_mount,
    decrypt_file_streaming,
    is_encrypted_storage_object,
    read_encrypted_header,
    resolve_storage_key_session,
)
from methyl_domain.storage_secrets import (
    ScopedStorageGrant,
    StorageGrantRequiredError,
    request_short_lived_storage_grant,
)
from methyl_worker.cloud_transfer import (
    TransferSettings,
    azure_download_blob,
    build_azure_blob_service,
    build_s3_client,
    credentials_mapping,
    file_sha256_hex,
    run_parallel,
    s3_download_file,
    should_skip_download,
)

logger = logging.getLogger(__name__)


def _safe_locator_fingerprint(raw: object) -> str:
    """Return a non-identifying 12-char SHA-256 fingerprint for log/error correlation."""
    return hashlib.sha256(str(raw or "").encode("utf-8", errors="replace")).hexdigest()[:12]

FASTQ_GLOB_PATTERNS: Sequence[str] = ("*.fastq.gz", "*.fq.gz", "*.fastq", "*.fq")
FASTQ_SUFFIXES: Sequence[str] = (".fastq.gz", ".fq.gz", ".fastq", ".fq")


@dataclass(frozen=True)
class RemoteObject:
    """Remote FASTQ object metadata used for idempotent download decisions."""

    name: str
    size: int
    mtime: float
    locator: str = ""


@dataclass(frozen=True)
class FastqSource:
    scheme: str
    bucket: str = ""
    container: str = ""
    account: str = ""
    prefix: str = ""
    local_root: Path | None = None
    s3_source: S3FastqSource | None = None
    azure_source: AzureFastqSource | None = None


@dataclass
class _CloudClients:
    """Reused authenticated clients for one ``download_from_source`` invocation."""

    s3: Any = field(default=None, repr=False)
    azure: Any = field(default=None, repr=False)
    grant: Optional[ScopedStorageGrant] = field(default=None, repr=False)
    grant_broker: Optional[Callable[[str, Optional[str]], ScopedStorageGrant]] = field(
        default=None, repr=False
    )
    now: Optional[datetime] = None


def _matches_fastq(name: str) -> bool:
    lowered = name.lower()
    return any(lowered.endswith(suffix) for suffix in FASTQ_SUFFIXES)


def _is_folder_uri(key_or_prefix: str) -> bool:
    if key_or_prefix.endswith("/"):
        return True
    leaf = key_or_prefix.rsplit("/", 1)[-1]
    return not _matches_fastq(leaf)


def _touch_mtime(local: Path, remote_mtime: float) -> None:
    """Stamp local mtime so a later run can skip an unchanged object.

    geesefs (S3-backed FUSE on ``/work``) returns EPERM from ``utime``.
    The bytes are already in place; a rejected stamp must not fail the fetch.
    """
    try:
        os.utime(local, (remote_mtime, remote_mtime))
    except OSError as exc:
        logger.warning("Could not set mtime on %s (%s); download kept", local, exc)


def _dt_to_mtime(value: datetime) -> float:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def _basename_from_key(key: str) -> str:
    return key.rstrip("/").rsplit("/", 1)[-1]


def _relative_to_prefix(key: str, prefix: str) -> str:
    normalized_key = key.rstrip("/")
    list_prefix = prefix
    if list_prefix and not list_prefix.endswith("/"):
        list_prefix += "/"
    if list_prefix and normalized_key.startswith(list_prefix):
        relative = normalized_key[len(list_prefix) :]
        if relative:
            return relative
    return _basename_from_key(normalized_key)


def _settings_from_resolved(resolved_config: Mapping[str, Any] | None) -> TransferSettings:
    if not resolved_config:
        return TransferSettings()
    slice_ = resolved_config.get("storage_transfer") or resolved_config.get(
        "storageTransfer"
    )
    return TransferSettings.from_config(slice_)


def _resolve_initial_grant(
    runtime: FastqSource,
    *,
    grant: Optional[ScopedStorageGrant],
    grant_broker: Optional[Callable[[str, Optional[str]], ScopedStorageGrant]],
    audit_client: Any,
    worker_id: Optional[int],
    identity_token: Optional[str],
    node_execution_id: Optional[int],
    storage_endpoint_name: Optional[str],
    now: Optional[datetime],
) -> Optional[ScopedStorageGrant]:
    if grant is not None:
        return grant
    creds_map: Mapping[str, Any] = {}
    if runtime.scheme == "s3" and runtime.s3_source is not None:
        creds_map = credentials_mapping(runtime.s3_source.credentials)
    elif runtime.scheme == "az" and runtime.azure_source is not None:
        creds_map = credentials_mapping(runtime.azure_source.credentials)
    if str(creds_map.get("authMode") or "") != "credential_ref":
        return None
    endpoint = (
        storage_endpoint_name
        or str(
            creds_map.get("storageEndpointName")
            or creds_map.get("credentialName")
            or creds_map.get("storageLocationRef")
            or ""
        ).strip()
    )
    if grant_broker is not None:
        key_hint = runtime.prefix if not _is_folder_uri(runtime.prefix) else None
        return grant_broker(endpoint, key_hint)
    if audit_client is not None and worker_id is not None and identity_token and node_execution_id:
        allowed_keys: List[str] = list(creds_map.get("allowedObjectKeys") or [])
        if not allowed_keys and not _is_folder_uri(runtime.prefix):
            allowed_keys = [runtime.prefix.lstrip("/")]
        return request_short_lived_storage_grant(
            audit_client,
            worker_id=worker_id,
            identity_token=identity_token,
            storage_endpoint_name=endpoint,
            node_execution_id=node_execution_id,
            allowed_object_keys=allowed_keys,
            now=now,
        )
    raise StorageGrantRequiredError(
        "FASTQ source uses authMode='credential_ref' and requires a short-lived grant "
        "from GoliathApp G2 (POST /v1/workers/storage/credentials)"
    )


def _emit_read_audit(
    *,
    audit_client: Any,
    worker_id: Optional[int],
    identity_token: Optional[str],
    node_execution_id: Optional[int],
    runtime: FastqSource,
    object_key: str,
    bytes_transferred: int,
    content_sha256: str,
    grant: Optional[ScopedStorageGrant],
    storage_endpoint_name: Optional[str],
) -> None:
    if audit_client is None or worker_id is None or not identity_token:
        return
    clean_key = object_key.lstrip("/")
    if not is_valid_storage_object_key(clean_key):
        return
    if runtime.scheme == "s3":
        provider_name = "s3"
        bucket_name = runtime.bucket
    elif runtime.scheme == "az":
        provider_name = "azure_blob"
        bucket_name = f"{runtime.account}/{runtime.container}"
    else:
        provider_name = "file"
        bucket_name = str(runtime.local_root or "")
    endpoint = storage_endpoint_name or (grant.storage_endpoint_name if grant is not None else None)
    correlation_id = grant.correlation_id if grant is not None and grant.correlation_id else None
    audit_client.report_storage_access_audit(
        worker_id=worker_id,
        identity_token=identity_token,
        bucket_or_container=bucket_name,
        object_key=clean_key,
        operation="read",
        provider=provider_name,
        bytes_transferred=bytes_transferred,
        node_execution_id=node_execution_id,
        storage_endpoint_name=endpoint,
        correlation_id=correlation_id,
        content_sha256=content_sha256,
        outcome="succeeded",
    )


@dataclass(frozen=True)
class DecryptedFastqWorkspace:
    """Scoped local temp directory holding decrypted (or legacy plaintext) FASTQs for one worker task."""

    temp_dir: Path
    files: List[str]
    provenance: List[RawReadFetchProvenance]

    @property
    def legacy_plaintext_keys(self) -> List[str]:
        return [p.object_key for p in self.provenance if p.is_legacy_plaintext]


def download_from_source_with_provenance(
    source: FastqSourceLocation,
    dest_dir: Path,
    *,
    resolved_config: Mapping[str, Any] | None = None,
    grant: Optional[ScopedStorageGrant] = None,
    grant_broker: Optional[Callable[[str, Optional[str]], ScopedStorageGrant]] = None,
    audit_client: Any = None,
    worker_id: Optional[int] = None,
    identity_token: Optional[str] = None,
    node_execution_id: Optional[int] = None,
    storage_endpoint_name: Optional[str] = None,
    key_session: Optional[StorageKeySession] = None,
    work_root: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> List[RawReadFetchProvenance]:
    """Copy or download all FASTQs for one sample into ``dest_dir`` and return per-file provenance.

    - Encrypted objects (``GLTHENC1``) require an active ``key_session`` (failing closed with
      ``StorageKeyProviderRequiredError`` if unconfigured) and are stream-decrypted into
      ``dest_dir`` (refusing shared ``/work``), deleting temporary ciphertext scratch.
    - Already-stored legacy plaintext objects remain readable for backward compatibility and
      are explicitly flagged (``is_legacy_plaintext=True`` + warning log without content/keys).
    """
    eff_key_session: Optional[StorageKeySession] = key_session
    owns_key_session = False
    if (
        eff_key_session is None
        and audit_client is not None
        and worker_id is not None
        and identity_token
        and node_execution_id is not None
        and node_execution_id > 0
        and hasattr(audit_client, "issue_storage_data_key")
        and hasattr(audit_client, "release_storage_data_key")
    ):
        eff_key_session, owns_key_session = resolve_storage_key_session(
            audit_client=audit_client,
            worker_id=worker_id,
            identity_token=identity_token,
            node_execution_id=node_execution_id,
            work_root=work_root,
        )
    elif eff_key_session is not None:
        eff_key_session, owns_key_session = resolve_storage_key_session(
            key_session=eff_key_session,
            work_root=work_root,
        )

    try:
        if eff_key_session is not None:
            assert_not_on_shared_work_mount(dest_dir, work_root=work_root)
        dest_dir.mkdir(parents=True, exist_ok=True)
        settings = _settings_from_resolved(resolved_config)
        runtime = _runtime_source_from_model(source)
        active_grant = _resolve_initial_grant(
            runtime,
            grant=grant,
            grant_broker=grant_broker,
            audit_client=audit_client,
            worker_id=worker_id,
            identity_token=identity_token,
            node_execution_id=node_execution_id,
            storage_endpoint_name=storage_endpoint_name,
            now=now,
        )
        clients = _CloudClients(
            grant=active_grant,
            grant_broker=grant_broker,
            now=now,
        )
        objects = _list_objects(runtime, clients, settings)
        if not objects:
            loc_label = getattr(source, "bucket", None) or getattr(source, "container", None) or "(local_root)"
            raise RuntimeError(
                f"No FASTQ files found at {runtime.scheme}://{loc_label} "
                f"(prefix_sha256={_safe_locator_fingerprint(getattr(source, 'prefix', ''))})"
            )

        def _one(obj: RemoteObject) -> RawReadFetchProvenance:
            target = dest_dir / obj.name
            if active_grant is not None:
                active_grant.assert_usable_for_key(obj.locator, now=now)
            if should_skip_download(
                target,
                obj.size,
                obj.mtime,
                mtime_tolerance_s=settings.mtime_tolerance_s,
            ):
                logger.info(
                    "Skipping unchanged FASTQ (locator_sha256=%s)",
                    _safe_locator_fingerprint(obj.locator),
                )
                pt_sha = file_sha256_hex(target)
                return RawReadFetchProvenance(
                    object_key=obj.locator,
                    local_path=str(target),
                    is_legacy_plaintext=not is_encrypted_storage_object(target),
                    data_key_id=None,
                    plaintext_sha256=pt_sha,
                    ciphertext_sha256=None,
                    plaintext_size=target.stat().st_size,
                    ciphertext_size=None,
                )

            if eff_key_session is not None:
                assert_not_on_shared_work_mount(target, work_root=work_root)
                with tempfile.TemporaryDirectory(prefix="goliath-s4-fq-dec-") as scratch_str:
                    ct_path = Path(scratch_str) / f"{obj.name}.enc"
                    _fetch_object(runtime, obj, ct_path, clients, settings)
                    ct_sha = file_sha256_hex(ct_path)
                    ct_size = ct_path.stat().st_size
                    if is_encrypted_storage_object(ct_path):
                        hdr = read_encrypted_header(ct_path)
                        ep_name = storage_endpoint_name or hdr.storage_endpoint_name
                        eff_obj_key = _effective_object_key(runtime, obj)
                        dek = eff_key_session.release_key(
                            data_key_id=hdr.data_key_id,
                            storage_endpoint_name=ep_name,
                            object_key=eff_obj_key,
                        )
                        dec_res = decrypt_file_streaming(
                            ct_path,
                            target,
                            data_key=dek,
                            expected_storage_endpoint_name=ep_name,
                            expected_object_key=eff_obj_key,
                            expected_data_key_id=hdr.data_key_id,
                            work_root=work_root,
                        )
                        prov = RawReadFetchProvenance(
                            object_key=eff_obj_key,
                            local_path=str(target),
                            is_legacy_plaintext=False,
                            data_key_id=hdr.data_key_id,
                            plaintext_sha256=dec_res.plaintext_sha256,
                            ciphertext_sha256=ct_sha,
                            plaintext_size=dec_res.plaintext_size,
                            ciphertext_size=ct_size,
                        )
                    else:
                        shutil.copyfile(ct_path, target)
                        logger.warning(
                            "Legacy plaintext raw read object downloaded without client-side encryption: "
                            "locator_sha256=%s, bytes=%d (flagged as legacy)",
                            _safe_locator_fingerprint(obj.locator),
                            ct_size,
                        )
                        prov = RawReadFetchProvenance(
                            object_key=obj.locator,
                            local_path=str(target),
                            is_legacy_plaintext=True,
                            data_key_id=None,
                            plaintext_sha256=ct_sha,
                            ciphertext_sha256=None,
                            plaintext_size=ct_size,
                            ciphertext_size=None,
                        )
                _touch_mtime(target, obj.mtime)
                _emit_read_audit(
                    audit_client=audit_client,
                    worker_id=worker_id,
                    identity_token=identity_token,
                    node_execution_id=node_execution_id,
                    runtime=runtime,
                    object_key=obj.locator,
                    bytes_transferred=ct_size,
                    content_sha256=ct_sha,
                    grant=active_grant,
                    storage_endpoint_name=storage_endpoint_name,
                )
                return prov

            _fetch_object(runtime, obj, target, clients, settings)
            if is_encrypted_storage_object(target):
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
                raise StorageKeyProviderRequiredError(
                    f"Encrypted raw read object (locator_sha256={_safe_locator_fingerprint(obj.locator)}) "
                    "requires an active key provider / G3 key session to decrypt"
                )
            _touch_mtime(target, obj.mtime)
            pt_sha = file_sha256_hex(target)
            pt_size = target.stat().st_size
            logger.warning(
                "Legacy plaintext raw read object downloaded without client-side encryption: "
                "locator_sha256=%s, bytes=%d (flagged as legacy)",
                _safe_locator_fingerprint(obj.locator),
                pt_size,
            )
            if audit_client is not None and worker_id is not None and identity_token:
                _emit_read_audit(
                    audit_client=audit_client,
                    worker_id=worker_id,
                    identity_token=identity_token,
                    node_execution_id=node_execution_id,
                    runtime=runtime,
                    object_key=obj.locator,
                    bytes_transferred=pt_size,
                    content_sha256=pt_sha,
                    grant=active_grant,
                    storage_endpoint_name=storage_endpoint_name,
                )
            return RawReadFetchProvenance(
                object_key=obj.locator,
                local_path=str(target),
                is_legacy_plaintext=True,
                data_key_id=None,
                plaintext_sha256=pt_sha,
                ciphertext_sha256=None,
                plaintext_size=pt_size,
                ciphertext_size=None,
            )

        ordered = sorted(objects, key=lambda item: item.name)
        return list(run_parallel(ordered, _one, max_workers=settings.max_concurrency))
    finally:
        if owns_key_session and eff_key_session is not None:
            eff_key_session.close()


def download_from_source(
    source: FastqSourceLocation,
    dest_dir: Path,
    *,
    resolved_config: Mapping[str, Any] | None = None,
    grant: Optional[ScopedStorageGrant] = None,
    grant_broker: Optional[Callable[[str, Optional[str]], ScopedStorageGrant]] = None,
    audit_client: Any = None,
    worker_id: Optional[int] = None,
    identity_token: Optional[str] = None,
    node_execution_id: Optional[int] = None,
    storage_endpoint_name: Optional[str] = None,
    key_session: Optional[StorageKeySession] = None,
    work_root: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> List[str]:
    """Copy or download all FASTQs for one sample into ``dest_dir`` (backward-compatible wrapper)."""
    prov = download_from_source_with_provenance(
        source,
        dest_dir,
        resolved_config=resolved_config,
        grant=grant,
        grant_broker=grant_broker,
        audit_client=audit_client,
        worker_id=worker_id,
        identity_token=identity_token,
        node_execution_id=node_execution_id,
        storage_endpoint_name=storage_endpoint_name,
        key_session=key_session,
        work_root=work_root,
        now=now,
    )
    return [item.local_path for item in prov]


@contextmanager
def decrypted_fastq_workspace(
    source: FastqSourceLocation,
    *,
    resolved_config: Mapping[str, Any] | None = None,
    grant: Optional[ScopedStorageGrant] = None,
    grant_broker: Optional[Callable[[str, Optional[str]], ScopedStorageGrant]] = None,
    audit_client: Any = None,
    worker_id: Optional[int] = None,
    identity_token: Optional[str] = None,
    node_execution_id: Optional[int] = None,
    storage_endpoint_name: Optional[str] = None,
    key_session: Optional[StorageKeySession] = None,
    base_dir: Optional[Path] = None,
    work_root: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> Iterator[DecryptedFastqWorkspace]:
    """Decrypt raw read files into an isolated 0700 local temp dir (off /work) and clean up on exit."""
    with TempDecryptedReadContext(base_dir=base_dir, work_root=work_root) as temp_dir:
        prov = download_from_source_with_provenance(
            source,
            temp_dir,
            resolved_config=resolved_config,
            grant=grant,
            grant_broker=grant_broker,
            audit_client=audit_client,
            worker_id=worker_id,
            identity_token=identity_token,
            node_execution_id=node_execution_id,
            storage_endpoint_name=storage_endpoint_name,
            key_session=key_session,
            work_root=work_root,
            now=now,
        )
        yield DecryptedFastqWorkspace(
            temp_dir=temp_dir,
            files=[item.local_path for item in prov],
            provenance=prov,
        )


def _effective_object_key(runtime: FastqSource, obj: RemoteObject) -> str:
    loc = obj.locator.lstrip("/")
    if runtime.scheme == "file" and runtime.prefix and "/" not in loc:
        return f"{runtime.prefix.strip('/')}/{loc}"
    return loc


def _runtime_source_from_model(source: FastqSourceLocation) -> FastqSource:
    if isinstance(source, FileFastqSource):
        local_root = resolve_file_local_root(source)
        return FastqSource(
            scheme="file",
            prefix=source.prefix,
            local_root=local_root,
        )
    if isinstance(source, S3FastqSource):
        return FastqSource(
            scheme="s3",
            bucket=source.bucket,
            prefix=source.prefix,
            s3_source=source,
        )
    if isinstance(source, AzureFastqSource):
        return FastqSource(
            scheme="az",
            account=source.account,
            container=source.container,
            prefix=source.prefix,
            azure_source=source,
        )
    raise RuntimeError(f"Unsupported fastq source type: {type(source)!r}")


def _list_objects(
    source: FastqSource, clients: _CloudClients, settings: TransferSettings
) -> List[RemoteObject]:
    if source.scheme == "file":
        return _list_local_objects(source)
    if source.scheme == "s3":
        return _list_s3_objects(source, clients, settings)
    if source.scheme == "az":
        return _list_azure_objects(source, clients, settings)
    raise RuntimeError(f"Unsupported source scheme {source.scheme!r}")


def _list_local_objects(source: FastqSource) -> List[RemoteObject]:
    root = source.local_root
    if root is None:
        raise RuntimeError("local FASTQ source is missing local_root")

    if root.is_file():
        if not _matches_fastq(root.name):
            raise RuntimeError(f"Source is not a FASTQ file: {root}")
        stat = root.stat()
        return [
            RemoteObject(
                name=root.name,
                size=stat.st_size,
                mtime=stat.st_mtime,
                locator=root.name,
            )
        ]

    if not root.is_dir():
        raise RuntimeError(f"fastq source not found: {root}")

    objects: List[RemoteObject] = []
    for pattern in FASTQ_GLOB_PATTERNS:
        for match in sorted(root.glob(pattern)):
            if not match.is_file():
                continue
            stat = match.stat()
            objects.append(
                RemoteObject(
                    name=match.name,
                    size=stat.st_size,
                    mtime=stat.st_mtime,
                    locator=match.name,
                )
            )
    return objects


def _fetch_object(
    source: FastqSource,
    obj: RemoteObject,
    target: Path,
    clients: _CloudClients,
    settings: TransferSettings,
) -> None:
    if source.scheme == "file":
        root = source.local_root
        if root is None:
            raise RuntimeError("local FASTQ source is missing local_root")
        src = root / obj.locator if root.is_dir() else root
        target.parent.mkdir(parents=True, exist_ok=True)
        # copyfile, not copy2: copystat calls utime/chmod, and geesefs returns
        # EPERM after the bytes are written.
        shutil.copyfile(src, target)
        return
    if source.scheme == "s3":
        if clients.s3 is None:
            if source.s3_source is None:
                raise RuntimeError("S3 download requires typed s3_source")
            clients.s3 = build_s3_client(
                credentials=credentials_mapping(source.s3_source.credentials),
                region=source.s3_source.region,
                endpoint_url=source.s3_source.endpointUrl,
                settings=settings,
                grant=clients.grant,
                grant_broker=clients.grant_broker,
                object_key=obj.locator,
                now=clients.now,
            )
        s3_download_file(
            clients.s3,
            bucket=source.bucket,
            key=obj.locator,
            target=target,
            settings=settings,
            grant=clients.grant,
            now=clients.now,
        )
        return
    if source.scheme == "az":
        if source.azure_source is None:
            raise RuntimeError("Azure download requires typed azure_source")
        if clients.azure is None:
            clients.azure = build_azure_blob_service(
                account=source.account,
                credentials=credentials_mapping(source.azure_source.credentials),
                settings=settings,
                grant=clients.grant,
                grant_broker=clients.grant_broker,
                object_key=obj.locator,
                now=clients.now,
            )
        blob_client = clients.azure.get_blob_client(
            container=source.container, blob=obj.locator
        )
        azure_download_blob(
            blob_client,
            target,
            settings=settings,
            grant=clients.grant,
            object_key=obj.locator,
            now=clients.now,
        )
        return
    raise RuntimeError(f"Unsupported source scheme {source.scheme!r}")


def _list_s3_objects(
    source: FastqSource, clients: _CloudClients, settings: TransferSettings
) -> List[RemoteObject]:
    if source.s3_source is None:
        raise RuntimeError("S3 fastq source missing typed configuration")
    prefix = source.prefix
    if clients.s3 is None:
        key_hint = prefix if not _is_folder_uri(prefix) else None
        clients.s3 = build_s3_client(
            credentials=credentials_mapping(source.s3_source.credentials),
            region=source.s3_source.region,
            endpoint_url=source.s3_source.endpointUrl,
            settings=settings,
            grant=clients.grant,
            grant_broker=clients.grant_broker,
            object_key=key_hint,
            now=clients.now,
        )
    client = clients.s3

    if not _is_folder_uri(prefix):
        if clients.grant is not None:
            clients.grant.assert_usable_for_key(prefix, now=clients.now)
        response = client.head_object(Bucket=source.bucket, Key=prefix)
        if not _matches_fastq(prefix):
            raise RuntimeError(f"S3 object is not a FASTQ file: s3://{source.bucket}/{prefix}")
        return [
            RemoteObject(
                name=_basename_from_key(prefix),
                size=int(response["ContentLength"]),
                mtime=_dt_to_mtime(response["LastModified"]),
                locator=prefix,
            )
        ]

    list_prefix = prefix if prefix.endswith("/") else f"{prefix}/"

    objects: List[RemoteObject] = []
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=source.bucket, Prefix=list_prefix):
        for item in page.get("Contents", []):
            key = str(item["Key"])
            if key.endswith("/") or not _matches_fastq(key):
                continue
            objects.append(
                RemoteObject(
                    name=_relative_to_prefix(key, list_prefix),
                    size=int(item["Size"]),
                    mtime=_dt_to_mtime(item["LastModified"]),
                    locator=key,
                )
            )
    return objects


def _list_azure_objects(
    source: FastqSource, clients: _CloudClients, settings: TransferSettings
) -> List[RemoteObject]:
    if source.azure_source is None:
        raise RuntimeError("Azure fastq source missing typed configuration")
    prefix = source.prefix
    if clients.azure is None:
        key_hint = prefix if not _is_folder_uri(prefix) else None
        clients.azure = build_azure_blob_service(
            account=source.account,
            credentials=credentials_mapping(source.azure_source.credentials),
            settings=settings,
            grant=clients.grant,
            grant_broker=clients.grant_broker,
            object_key=key_hint,
            now=clients.now,
        )
    service = clients.azure
    container_client = service.get_container_client(source.container)

    if not _is_folder_uri(prefix):
        if clients.grant is not None:
            clients.grant.assert_usable_for_key(prefix, now=clients.now)
        blob_client = container_client.get_blob_client(prefix)
        props = blob_client.get_blob_properties()
        if not _matches_fastq(prefix):
            raise RuntimeError(
                f"Azure blob is not a FASTQ file: {source.account}@{source.container}/{prefix}"
            )
        return [
            RemoteObject(
                name=_basename_from_key(prefix),
                size=int(props.size),
                mtime=_dt_to_mtime(props.last_modified),
                locator=prefix,
            )
        ]

    list_prefix = prefix if prefix.endswith("/") else f"{prefix}/"

    objects: List[RemoteObject] = []
    for blob in container_client.list_blobs(name_starts_with=list_prefix):
        name = blob.name
        if name.endswith("/") or not _matches_fastq(name):
            continue
        objects.append(
            RemoteObject(
                name=_relative_to_prefix(name, list_prefix),
                size=int(blob.size),
                mtime=_dt_to_mtime(blob.last_modified),
                locator=name,
            )
        )
    return objects


__all__ = [
    "DEFAULT_CHUNK_SIZE",
    "FASTQ_GLOB_PATTERNS",
    "FASTQ_SUFFIXES",
    "FastqSource",
    "RemoteObject",
    "download_from_source",
]
