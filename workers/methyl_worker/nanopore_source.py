"""Download per-sample Nanopore reads (uBAM, linear modBAM, or POD5) from file, S3, or Azure Blob."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List, Mapping, Optional, Sequence

from methyl_domain.fastq_storage import (
    AzureFastqSource,
    FastqSourceLocation,
    FileFastqSource,
    S3FastqSource,
    resolve_file_local_root,
)
from methyl_worker.cloud_transfer import (
    TransferSettings,
    azure_download_blob,
    build_azure_blob_service,
    build_s3_client,
    credentials_mapping,
    run_parallel,
    s3_download_file,
    should_skip_download,
)

logger = logging.getLogger(__name__)

NANOPORE_SUFFIXES: Sequence[str] = (
    ".bam",
    ".bai",
    ".pod5",
    ".fastq.gz",
    ".fq.gz",
    ".fastq",
    ".fq",
)
_FASTQ_SUFFIXES: Sequence[str] = (".fastq.gz", ".fq.gz", ".fastq", ".fq")


@dataclass(frozen=True)
class NanoporeRemoteObject:
    """Remote Nanopore object metadata used for idempotent download decisions."""

    name: str
    size: int
    mtime: float
    locator: str = ""


@dataclass(frozen=True)
class NanoporeSource:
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
    s3: Any = field(default=None, repr=False)
    azure: Any = field(default=None, repr=False)


def _matches_nanopore_file(name: str) -> bool:
    lowered = name.lower()
    return any(lowered.endswith(suffix) for suffix in NANOPORE_SUFFIXES)


def _is_folder_uri(key_or_prefix: str) -> bool:
    if key_or_prefix.endswith("/"):
        return True
    leaf = key_or_prefix.rsplit("/", 1)[-1]
    return not _matches_nanopore_file(leaf)


def _touch_mtime(local: Path, remote_mtime: float) -> None:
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
    slice_ = resolved_config.get("storage_transfer") or resolved_config.get("storageTransfer")
    return TransferSettings.from_config(slice_)


def _bam_is_aligned_sorted(bam_path: Path) -> Optional[bool]:
    """Return True if aligned & coordinate-sorted, False if unaligned/unsorted, None if unreadable."""
    try:
        import pysam  # type: ignore

        with pysam.AlignmentFile(str(bam_path), "rb", check_sq=False) as bam:
            header = bam.header.to_dict()
            sq = header.get("SQ") or []
            so = (header.get("HD") or {}).get("SO")
            return bool(sq) and so == "coordinate"
    except Exception:
        pass
    samtools = shutil.which("samtools")
    if samtools:
        proc = subprocess.run(
            [samtools, "view", "-H", str(bam_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            lines = proc.stdout.splitlines()
            has_sq = any(line.startswith("@SQ") for line in lines)
            has_coord = any(line.startswith("@HD") and "SO:coordinate" in line for line in lines)
            return has_sq and has_coord
    return None


def detect_nanopore_input_kind(paths: Sequence[str | Path]) -> str:
    """Classify downloaded sample files as 'pod5', 'modbam', 'ubam', 'fastq', or 'mixed'."""
    kinds: set[str] = set()
    for raw in paths:
        p = Path(str(raw))
        low = p.name.lower()
        if low.endswith(".bai"):
            continue
        if low.endswith(".pod5"):
            kinds.add("pod5")
        elif any(low.endswith(s) for s in _FASTQ_SUFFIXES):
            kinds.add("fastq")
        elif low.endswith(".bam"):
            aligned = _bam_is_aligned_sorted(p) if p.is_file() else None
            if aligned is True:
                kinds.add("modbam")
            elif aligned is False:
                kinds.add("ubam")
            elif ".modbam" in low or ".aligned" in low:
                kinds.add("modbam")
            else:
                kinds.add("ubam")
    if not kinds:
        return "ubam"
    if len(kinds) == 1:
        return next(iter(kinds))
    return "mixed"


def _redact_source_summary(source: FastqSourceLocation) -> str:
    """Return a non-secret description of ``source`` suitable for logs and errors."""
    if isinstance(source, FileFastqSource):
        return f"file://{source.basePath}/{source.prefix}".rstrip("/")
    if isinstance(source, S3FastqSource):
        return f"s3://{source.bucket}/{source.prefix}"
    if isinstance(source, AzureFastqSource):
        return f"az://{source.account}@{source.container}/{source.prefix}"
    return type(source).__name__


def download_nanopore_from_source(
    source: FastqSourceLocation,
    dest_dir: Path,
    *,
    resolved_config: Mapping[str, Any] | None = None,
) -> List[str]:
    """Copy or download Nanopore reads (.bam/.bai/.pod5/.fastq*) into ``dest_dir``."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    settings = _settings_from_resolved(resolved_config)
    runtime = _runtime_source_from_model(source)
    clients = _CloudClients()
    objects = _list_objects(runtime, clients, settings)
    if not objects:
        raise RuntimeError(f"No Nanopore read files found at {_redact_source_summary(source)}")

    def _one(obj: NanoporeRemoteObject) -> str:
        rel = Path(obj.name)
        target = (dest_dir / rel).resolve()
        dest_resolved = dest_dir.resolve()
        if target != dest_resolved and dest_resolved not in target.parents:
            raise RuntimeError(f"Unsafe relative path in Nanopore source: {obj.name!r}")
        if should_skip_download(
            target,
            obj.size,
            obj.mtime,
            mtime_tolerance_s=settings.mtime_tolerance_s,
        ):
            logger.info("Skipping unchanged Nanopore file %s", target)
        else:
            _fetch_object(runtime, obj, target, clients, settings)
            _touch_mtime(target, obj.mtime)
        return str(target)

    ordered = sorted(objects, key=lambda item: item.name)
    paths = run_parallel(ordered, _one, max_workers=settings.max_concurrency)
    return list(paths)


def _runtime_source_from_model(source: FastqSourceLocation) -> NanoporeSource:
    if isinstance(source, FileFastqSource):
        return NanoporeSource(
            scheme="file",
            prefix=source.prefix,
            local_root=resolve_file_local_root(source),
        )
    if isinstance(source, S3FastqSource):
        return NanoporeSource(
            scheme="s3",
            bucket=source.bucket,
            prefix=source.prefix,
            s3_source=source,
        )
    if isinstance(source, AzureFastqSource):
        return NanoporeSource(
            scheme="az",
            account=source.account,
            container=source.container,
            prefix=source.prefix,
            azure_source=source,
        )
    raise RuntimeError(f"Unsupported Nanopore source type: {type(source)!r}")


def _list_objects(
    source: NanoporeSource, clients: _CloudClients, settings: TransferSettings
) -> List[NanoporeRemoteObject]:
    if source.scheme == "file":
        return _list_local_objects(source)
    if source.scheme == "s3":
        return _list_s3_objects(source, clients, settings)
    if source.scheme == "az":
        return _list_azure_objects(source, clients, settings)
    raise RuntimeError(f"Unsupported source scheme {source.scheme!r}")


def _list_local_objects(source: NanoporeSource) -> List[NanoporeRemoteObject]:
    root = source.local_root
    if root is None:
        raise RuntimeError("local Nanopore source is missing local_root")

    if root.is_file():
        if not _matches_nanopore_file(root.name):
            raise RuntimeError(f"Source is not a supported Nanopore file: {root}")
        stat = root.stat()
        objects = [
            NanoporeRemoteObject(
                name=root.name,
                size=stat.st_size,
                mtime=stat.st_mtime,
                locator=root.name,
            )
        ]
        bai_sidecar = Path(f"{root}.bai")
        if root.name.lower().endswith(".bam") and bai_sidecar.is_file():
            bai_stat = bai_sidecar.stat()
            objects.append(
                NanoporeRemoteObject(
                    name=bai_sidecar.name,
                    size=bai_stat.st_size,
                    mtime=bai_stat.st_mtime,
                    locator=bai_sidecar.name,
                )
            )
        return objects

    if not root.is_dir():
        raise RuntimeError(f"Nanopore source not found: {root}")

    seen_rel: set[str] = set()
    objects: List[NanoporeRemoteObject] = []
    for match in sorted(root.rglob("*")):
        if not match.is_file() or not _matches_nanopore_file(match.name):
            continue
        rel = match.relative_to(root).as_posix()
        if rel in seen_rel:
            continue
        seen_rel.add(rel)
        stat = match.stat()
        objects.append(
            NanoporeRemoteObject(name=rel, size=stat.st_size, mtime=stat.st_mtime, locator=rel)
        )
    return objects


def _fetch_object(
    source: NanoporeSource,
    obj: NanoporeRemoteObject,
    target: Path,
    clients: _CloudClients,
    settings: TransferSettings,
) -> None:
    if source.scheme == "file":
        root = source.local_root
        if root is None:
            raise RuntimeError("local Nanopore source is missing local_root")
        src = (root / obj.locator) if root.is_dir() else (root.parent / obj.locator)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)
        return
    if source.scheme == "s3":
        if source.s3_source is None:
            raise RuntimeError("S3 download requires typed s3_source")
        if clients.s3 is None:
            clients.s3 = build_s3_client(
                credentials=credentials_mapping(source.s3_source.credentials),
                region=source.s3_source.region,
                endpoint_url=source.s3_source.endpointUrl,
                settings=settings,
            )
        s3_download_file(
            clients.s3,
            bucket=source.bucket,
            key=obj.locator,
            target=target,
            settings=settings,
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
            )
        blob_client = clients.azure.get_blob_client(container=source.container, blob=obj.locator)
        azure_download_blob(blob_client, target, settings=settings)
        return
    raise RuntimeError(f"Unsupported source scheme {source.scheme!r}")


def _list_s3_objects(
    source: NanoporeSource, clients: _CloudClients, settings: TransferSettings
) -> List[NanoporeRemoteObject]:
    if source.s3_source is None:
        raise RuntimeError("S3 Nanopore source missing typed configuration")
    prefix = source.prefix
    if clients.s3 is None:
        clients.s3 = build_s3_client(
            credentials=credentials_mapping(source.s3_source.credentials),
            region=source.s3_source.region,
            endpoint_url=source.s3_source.endpointUrl,
            settings=settings,
        )
    client = clients.s3

    if not _is_folder_uri(prefix):
        response = client.head_object(Bucket=source.bucket, Key=prefix)
        if not _matches_nanopore_file(prefix):
            raise RuntimeError(f"S3 object is not a Nanopore file: s3://{source.bucket}/{prefix}")
        return [
            NanoporeRemoteObject(
                name=_basename_from_key(prefix),
                size=int(response["ContentLength"]),
                mtime=_dt_to_mtime(response["LastModified"]),
                locator=prefix,
            )
        ]

    list_prefix = prefix if prefix.endswith("/") else f"{prefix}/"
    objects: List[NanoporeRemoteObject] = []
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=source.bucket, Prefix=list_prefix):
        for item in page.get("Contents", []):
            key = str(item["Key"])
            if key.endswith("/") or not _matches_nanopore_file(key):
                continue
            objects.append(
                NanoporeRemoteObject(
                    name=_relative_to_prefix(key, list_prefix),
                    size=int(item["Size"]),
                    mtime=_dt_to_mtime(item["LastModified"]),
                    locator=key,
                )
            )
    return objects


def _list_azure_objects(
    source: NanoporeSource, clients: _CloudClients, settings: TransferSettings
) -> List[NanoporeRemoteObject]:
    if source.azure_source is None:
        raise RuntimeError("Azure Nanopore source missing typed configuration")
    if clients.azure is None:
        clients.azure = build_azure_blob_service(
            account=source.account,
            credentials=credentials_mapping(source.azure_source.credentials),
            settings=settings,
        )
    service = clients.azure
    container_client = service.get_container_client(source.container)
    prefix = source.prefix

    if not _is_folder_uri(prefix):
        blob_client = container_client.get_blob_client(prefix)
        props = blob_client.get_blob_properties()
        if not _matches_nanopore_file(prefix):
            raise RuntimeError(
                f"Azure blob is not a Nanopore file: {source.account}@{source.container}/{prefix}"
            )
        return [
            NanoporeRemoteObject(
                name=_basename_from_key(prefix),
                size=int(props.size),
                mtime=_dt_to_mtime(props.last_modified),
                locator=prefix,
            )
        ]

    list_prefix = prefix if prefix.endswith("/") else f"{prefix}/"
    objects: List[NanoporeRemoteObject] = []
    for blob in container_client.list_blobs(name_starts_with=list_prefix):
        name = blob.name
        if name.endswith("/") or not _matches_nanopore_file(name):
            continue
        objects.append(
            NanoporeRemoteObject(
                name=_relative_to_prefix(name, list_prefix),
                size=int(blob.size),
                mtime=_dt_to_mtime(blob.last_modified),
                locator=name,
            )
        )
    return objects
