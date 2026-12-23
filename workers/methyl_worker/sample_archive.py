"""Upload sample artifacts (FASTQs, QC JSON, HDF5) to durable sample storage.

Enforces HIPAA O6 (no BAM export), O14/O8/O15 (de-id & CpG policy), S5 (SHA-256 integrity
and object lock retention), S3 (platform-brokered short-lived grants & audit reporting),
and S4 (client-side streaming AES-256-GCM encryption with lease-bound G3 data keys).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, List, Mapping, Optional, Sequence, Tuple

from methyl_domain.coded_ids import (
    is_valid_storage_object_key,
    validate_patient_code,
    validate_sample_code,
    validate_storage_object_key,
)
from methyl_domain.cpg_matrix_policy import CpgMatrixPolicy
from methyl_domain.deid_export import (
    DeidentificationDetermination,
    DeidExportError,
    ExportedArtifact,
    GateLedger,
    admit_intake_batch,
    assert_file_kind_exportable,
    build_provider_object_metadata,
    generate_uuid_object_key,
    infer_file_kind,
    rewrite_fastq_file,
    sanitize_h5_file,
    sanitize_qc_json_file,
    sha256_file,
)
from methyl_domain.sample_storage import (
    AzureSampleDestination,
    FileSampleDestination,
    SampleDestinationLocation,
    S3SampleDestination,
    resolve_file_local_root,
)
from methyl_domain.storage_endpoint_policy import (
    StorageEndpointConfig,
    assert_bucket_classification_routing,
    assert_phi_endpoint_encrypted,
)
from methyl_domain.storage_encryption import (
    DEFAULT_CHUNK_SIZE,
    FORMAT_VERSION,
    EncryptedObjectManifest,
    LeaseBoundStorageKeySession,
    StorageKeyProviderRequiredError,
    StorageKeySession,
    build_encrypted_manifest,
    encrypt_file_streaming,
    is_production_storage_mode,
    is_raw_read_file,
    resolve_storage_key_session,
)
from methyl_domain.storage_secrets import (
    ScopedStorageGrant,
    StorageGrantRequiredError,
    request_short_lived_storage_grant,
)
from methyl_utils.local_align import is_non_exportable_alignment_path
from methyl_worker.cloud_transfer import (
    TransferSettings,
    azure_upload_blob,
    build_azure_blob_service,
    build_s3_client,
    credentials_mapping,
    file_sha256_hex,
    s3_upload_file,
    should_skip_azure_upload,
    should_skip_s3_upload,
)
from pydantic import TypeAdapter

logger = logging.getLogger(__name__)

H5_SUFFIX = ".h5"
FASTQ_GLOBS = ("*.fastq.gz", "*.fq.gz", "*.fastq", "*.fq")
RAW_METRICS_SUFFIXES = (".pb_metrics.json",)


@dataclass(frozen=True)
class UploadTarget:
    scheme: str
    bucket: str = ""
    container: str = ""
    account: str = ""
    prefix: str = ""
    local_root: Path | None = None
    s3_dest: S3SampleDestination | None = None
    azure_dest: AzureSampleDestination | None = None


@dataclass
class _CloudClients:
    s3: Any = field(default=None, repr=False)
    azure: Any = field(default=None, repr=False)
    settings: TransferSettings = field(default_factory=TransferSettings)
    grant: Optional[ScopedStorageGrant] = field(default=None, repr=False)
    grant_broker: Optional[Callable[[str, Optional[str]], ScopedStorageGrant]] = field(
        default=None, repr=False
    )
    now: Optional[datetime] = None


def _remote_key(prefix: str, relative_path: str) -> str:
    norm = prefix.rstrip("/")
    rel = relative_path.lstrip("/")
    if not norm:
        return rel
    return f"{norm}/{rel}"


def _should_skip_s3(client: Any, bucket: str, key: str, local: Path) -> bool:
    return should_skip_s3_upload(client, bucket=bucket, key=key, local=local)


def _should_skip_azure(blob_client: Any, local: Path) -> bool:
    return should_skip_azure_upload(blob_client, local)


def _destination_endpoint_name(
    target: UploadTarget, explicit: Optional[str] = None
) -> Optional[str]:
    if explicit:
        return explicit.strip()
    creds: Mapping[str, Any] = {}
    if target.scheme == "s3" and target.s3_dest is not None:
        creds = credentials_mapping(target.s3_dest.credentials)
    elif target.scheme == "az" and target.azure_dest is not None:
        creds = credentials_mapping(target.azure_dest.credentials)
    ep = (
        creds.get("storageEndpointName")
        or creds.get("credentialName")
        or creds.get("storageLocationRef")
    )
    return str(ep).strip() if ep else None


def _resolve_upload_grant(
    target: UploadTarget,
    *,
    allowed_object_keys: Sequence[str],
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
    creds: Mapping[str, Any] = {}
    if target.scheme == "s3" and target.s3_dest is not None:
        creds = credentials_mapping(target.s3_dest.credentials)
    elif target.scheme == "az" and target.azure_dest is not None:
        creds = credentials_mapping(target.azure_dest.credentials)
    if str(creds.get("authMode") or "") != "credential_ref":
        return None
    endpoint = _destination_endpoint_name(target, storage_endpoint_name) or ""
    if grant_broker is not None:
        first_key = allowed_object_keys[0] if allowed_object_keys else None
        return grant_broker(endpoint, first_key)
    if audit_client is not None and worker_id is not None and identity_token and node_execution_id:
        keys = list(allowed_object_keys) or list(creds.get("allowedObjectKeys") or [])
        return request_short_lived_storage_grant(
            audit_client,
            worker_id=worker_id,
            identity_token=identity_token,
            storage_endpoint_name=endpoint,
            node_execution_id=node_execution_id,
            allowed_object_keys=keys,
            now=now,
        )
    raise StorageGrantRequiredError(
        "Sample destination uses authMode='credential_ref' and requires a short-lived grant "
        "from GoliathApp G2 (POST /v1/workers/storage/credentials)"
    )


def _ensure_s3(
    clients: _CloudClients,
    dest: S3SampleDestination,
    *,
    object_key: Optional[str] = None,
) -> Any:
    if clients.s3 is None:
        clients.s3 = build_s3_client(
            credentials=credentials_mapping(dest.credentials),
            region=dest.region,
            endpoint_url=dest.endpointUrl,
            settings=clients.settings,
            grant=clients.grant,
            grant_broker=clients.grant_broker,
            object_key=object_key,
            now=clients.now,
        )
    return clients.s3


def _ensure_azure(
    clients: _CloudClients,
    dest: AzureSampleDestination,
    *,
    object_key: Optional[str] = None,
) -> Any:
    if clients.azure is None:
        clients.azure = build_azure_blob_service(
            account=dest.account,
            credentials=credentials_mapping(dest.credentials),
            settings=clients.settings,
            grant=clients.grant,
            grant_broker=clients.grant_broker,
            object_key=object_key,
            now=clients.now,
        )
    return clients.azure


def _target_from_model(dest: SampleDestinationLocation) -> UploadTarget:
    if isinstance(dest, FileSampleDestination):
        return UploadTarget(
            scheme="file",
            prefix=dest.prefix,
            local_root=resolve_file_local_root(dest),
        )
    if isinstance(dest, S3SampleDestination):
        return UploadTarget(
            scheme="s3",
            bucket=dest.bucket,
            prefix=dest.prefix,
            s3_dest=dest,
        )
    if isinstance(dest, AzureSampleDestination):
        return UploadTarget(
            scheme="az",
            account=dest.account,
            container=dest.container,
            prefix=dest.prefix,
            azure_dest=dest,
        )
    raise RuntimeError(f"Unsupported sample destination: {type(dest)!r}")


def _is_deid_mode_enabled(explicit: Optional[bool] = None) -> bool:
    if explicit is not None:
        return explicit
    return (
        os.environ.get("GOLIATH_DEID_EXPORT", "").strip() == "1"
        or os.environ.get("GOLIATH_REQUIRE_UUID_OBJECT_KEYS", "").strip() == "1"
        or os.environ.get("GOLIATH_REAL_DATA_TARGET", "").strip() == "1"
    )


def _assert_exportable_file(
    local: Path,
    relative_path: str,
    *,
    determination: Optional[DeidentificationDetermination] = None,
    enforce_catalog: bool = False,
) -> None:
    if is_non_exportable_alignment_path(local) or is_non_exportable_alignment_path(relative_path):
        raise ValueError(
            f"Refusing to archive/upload non-exportable alignment file: {local.name} "
            "(BAM/BAI/CRAM/CRAI/SAM must never leave worker-local scratch)"
        )
    if enforce_catalog or determination is not None:
        kind = infer_file_kind(local)
        assert_file_kind_exportable(kind, determination=determination)


def _assert_no_alignment_files_in_dir(directory: Path) -> None:
    if not directory.is_dir():
        return
    for item in sorted(directory.iterdir()):
        if item.is_file() and is_non_exportable_alignment_path(item):
            raise ValueError(
                f"Refusing to archive directory {directory} containing non-exportable "
                f"alignment file {item.name} (BAM/BAI/CRAM/CRAI/SAM must stay on worker-local scratch)"
            )


def _upload_one(
    local: Path,
    relative_path: str,
    target: UploadTarget,
    clients: _CloudClients,
    *,
    local_sha256: str | None = None,
    provider_metadata: Optional[Mapping[str, str]] = None,
    determination: Optional[DeidentificationDetermination] = None,
    enforce_deid: bool = False,
    audit_client: Any = None,
    worker_id: Optional[int] = None,
    identity_token: Optional[str] = None,
    node_execution_id: Optional[int] = None,
    storage_endpoint_name: Optional[str] = None,
    supports_object_lock: bool = False,
    object_lock_mode: Optional[str] = None,
    locked_until_utc: Optional[datetime] = None,
) -> Tuple[bool, str]:
    """Upload file using SHA-256 integrity, optional object lock, and scoped grant; return (uploaded?, sha256_hex)."""
    _assert_exportable_file(
        local,
        relative_path,
        determination=determination,
        enforce_catalog=enforce_deid,
    )
    key = relative_path if enforce_deid and not target.prefix else _remote_key(target.prefix, relative_path)
    if target.scheme in {"s3", "az"} and (enforce_deid or _is_deid_mode_enabled()):
        validate_storage_object_key(key)
    if clients.grant is not None:
        clients.grant.assert_usable_for_key(key, now=clients.now)

    sha = local_sha256.lower() if local_sha256 is not None else file_sha256_hex(local)
    # O8: provider metadata is strictly closed to content-sha256 and format-version.
    meta = dict(provider_metadata) if provider_metadata is not None else build_provider_object_metadata(sha)
    if set(meta.keys()) != {"content-sha256", "format-version"}:
        raise DeidExportError("provider_metadata_disallowed")

    def _emit_audit() -> None:
        if audit_client is None or worker_id is None or not identity_token:
            return
        if not enforce_deid and not is_valid_storage_object_key(key):
            return
        if target.scheme == "s3":
            bucket_name = target.bucket
            provider_name = "s3"
        elif target.scheme == "az":
            bucket_name = f"{target.account}/{target.container}"
            provider_name = "azure_blob"
        else:
            bucket_name = str(target.local_root or "")
            provider_name = "file"
        ep_name = _destination_endpoint_name(target, storage_endpoint_name) or (
            clients.grant.storage_endpoint_name if clients.grant is not None else None
        )
        corr_id = (
            clients.grant.correlation_id
            if clients.grant is not None and clients.grant.correlation_id
            else None
        )
        audit_client.report_storage_access_audit(
            worker_id=worker_id,
            identity_token=identity_token,
            bucket_or_container=bucket_name,
            object_key=validate_storage_object_key(key),
            operation="write",
            provider=provider_name,
            bytes_transferred=local.stat().st_size,
            node_execution_id=node_execution_id,
            storage_endpoint_name=ep_name,
            correlation_id=corr_id,
            content_sha256=sha,
            outcome="succeeded",
        )

    if target.scheme == "file":
        root = target.local_root
        if root is None:
            raise RuntimeError("file sampleDestination missing local_root")
        dest_path = root / relative_path
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if (
            dest_path.is_file()
            and dest_path.stat().st_size == local.stat().st_size
            and file_sha256_hex(dest_path) == sha
        ):
            return False, sha
        # copyfile, not copy2: a file destination on geesefs /work rejects copystat.
        shutil.copyfile(local, dest_path)
        _emit_audit()
        return True, sha

    if target.scheme == "s3":
        assert target.s3_dest is not None
        client = _ensure_s3(clients, target.s3_dest, object_key=key)
        if should_skip_s3_upload(
            client, bucket=target.bucket, key=key, local=local, local_sha256=sha
        ):
            logger.info("Skipping unchanged s3://%s/%s", target.bucket, key)
            return False, sha
        s3_upload_file(
            client,
            bucket=target.bucket,
            key=key,
            local=local,
            settings=clients.settings,
            extra_args={"Metadata": meta},
            supports_object_lock=supports_object_lock,
            object_lock_mode=object_lock_mode,
            locked_until_utc=locked_until_utc,
            grant=clients.grant,
            now=clients.now,
        )
        _emit_audit()
        return True, sha

    if target.scheme == "az":
        assert target.azure_dest is not None
        service = _ensure_azure(clients, target.azure_dest, object_key=key)
        blob_client = service.get_blob_client(container=target.container, blob=key)
        if should_skip_azure_upload(blob_client, local, local_sha256=sha):
            logger.info("Skipping unchanged %s/%s", target.container, key)
            return False, sha
        azure_upload_blob(
            blob_client,
            local,
            settings=clients.settings,
            metadata=meta,
            supports_object_lock=supports_object_lock,
            locked_until_utc=locked_until_utc,
            grant=clients.grant,
            object_key=key,
            now=clients.now,
        )
        _emit_audit()
        return True, sha

    raise RuntimeError(f"Unsupported destination scheme {target.scheme!r}")


def _collect_fastqs(sample_dir: Path, sample_root: Optional[Path] = None) -> List[Path]:
    paths: List[Path] = []
    seen: set[str] = set()
    bases: List[Path] = []
    if sample_root is not None:
        bases.append(Path(sample_root))
    bases.append(Path(sample_dir))
    for base in bases:
        if not base.is_dir():
            continue
        key = str(base.resolve()) if base.exists() else str(base)
        if key in seen:
            continue
        seen.add(key)
        for pattern in FASTQ_GLOBS:
            paths.extend(sorted(base.glob(pattern)))
    trimmed = [p for p in paths if ".trimmed." in p.name]
    if trimmed:
        return trimmed
    # Prefer unique basenames; arm-leaf copies (hardlinks) after root originals.
    by_name: dict[str, Path] = {}
    for path in paths:
        by_name.setdefault(path.name, path)
    return list(by_name.values())


def _resolve_alignment_qc_path(
    sample_dir: Path,
    sample_id: str,
    alignment_qc_path: Optional[str | Path],
    project_path: Optional[str | Path],
) -> Optional[Path]:
    if alignment_qc_path:
        path = Path(str(alignment_qc_path))
        if path.is_file():
            return path
    candidate = sample_dir / f"{sample_id}.json"
    if candidate.is_file():
        return candidate
    nano_candidate = sample_dir / f"{sample_id}.alignment_qc.json"
    if nano_candidate.is_file():
        return nano_candidate
    if project_path:
        try:
            from methyl_alignment_qc.project_resolver import resolve_alignment_qc_config

            cfg = resolve_alignment_qc_config(str(project_path))
            out = Path(cfg.output_dir) / f"{sample_id}.json"
            if out.is_file():
                return out
        except Exception:
            logger.debug("Could not resolve alignment QC from project", exc_info=True)
    return None


def _artifact_entries(
    *,
    sample_dir: Path,
    sample_id: str,
    mode: str,
    alignment_qc_path: Optional[str | Path],
    project_path: Optional[str | Path],
    sample_root: Optional[Path] = None,
) -> List[Tuple[Path, str]]:
    """Return (local_path, archive_relative_path) pairs."""
    entries: List[Tuple[Path, str]] = []

    align = _resolve_alignment_qc_path(sample_dir, sample_id, alignment_qc_path, project_path)
    if align is not None:
        entries.append((align, "qc/alignment.json"))

    extraction_qc = sample_dir / f"{sample_id}.extraction_qc.json"
    if extraction_qc.is_file():
        entries.append((extraction_qc, "qc/extraction_qc.json"))

    manifest = sample_dir / f"{sample_id}.extraction_manifest.json"
    if manifest.is_file() and mode == "full":
        entries.append((manifest, "qc/extraction_manifest.json"))

    log_path = sample_dir / f"{sample_id}.sample_prep_log.jsonl"
    if log_path.is_file():
        entries.append((log_path, "qc/sample_prep_log.jsonl"))

    if mode == "full":
        for fq in _collect_fastqs(sample_dir, sample_root=sample_root):
            entries.append((fq, f"fastq/{fq.name}"))
        for h5 in sorted(sample_dir.glob(f"*{H5_SUFFIX}")):
            entries.append((h5, f"h5/{h5.name}"))

    # methylGrapher WGBS provenance (align + extract) — archive when present.
    for name, rel in (
        (f"{sample_id}.alignment.gaf", f"pangenome/{sample_id}.alignment.gaf"),
        (f"{sample_id}.conversion_report.txt", f"pangenome/{sample_id}.conversion_report.txt"),
        (f"{sample_id}.methylgrapher_align.log", f"pangenome/{sample_id}.methylgrapher_align.log"),
        (f"{sample_id}.methylgrapher_extract.log", f"pangenome/{sample_id}.methylgrapher_extract.log"),
        (f"{sample_id}.alignment_metrics.json", f"pangenome/{sample_id}.alignment_metrics.json"),
        (f"{sample_id}.motifs_summary.json", f"qc/{sample_id}.motifs_summary.json"),
        (f"{sample_id}.deduplicate_metrics.txt", f"qc/{sample_id}.deduplicate_metrics.txt"),
        (f"{sample_id}.qc-metrics.tar", f"qc/{sample_id}.qc-metrics.tar"),
    ):
        path = sample_dir / name
        if path.is_file():
            entries.append((path, rel))

    return entries


def _settings_from_resolved(resolved_config: Mapping[str, Any] | None) -> TransferSettings:
    if not resolved_config:
        return TransferSettings()
    slice_ = resolved_config.get("storage_transfer") or resolved_config.get(
        "storageTransfer"
    )
    return TransferSettings.from_config(slice_)


ALLOWED_SAMPLE_REJECT_REASONS: frozenset[str] = frozenset(
    {
        "qc_failed",
        "alignment_qc_failed",
        "alignment_qc_failed_after_retry",
        "extraction_qc_failed",
        "nanopore_align_qc_failed",
        "proteomics_qc_failed",
        "rna_qc_failed",
    }
)


def validate_reject_reason(reject_reason: Optional[str]) -> Optional[str]:
    if reject_reason is None:
        return None
    if reject_reason not in ALLOWED_SAMPLE_REJECT_REASONS:
        raise ValueError(
            f"reject_reason must be an allowed reason code, got {reject_reason!r}"
        )
    return reject_reason


def _prepare_deid_entry(
    *,
    local: Path,
    study_code: str,
    staging_dir: Path,
    determination: Optional[DeidentificationDetermination],
    cpg_policy: Optional[CpgMatrixPolicy],
    key_session: Optional[StorageKeySession] = None,
    subject_code: Optional[str] = None,
    storage_endpoint_name: Optional[str] = None,
    encrypt_chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> Tuple[ExportedArtifact, Optional[str], Optional[EncryptedObjectManifest]]:
    kind = infer_file_kind(local)
    if kind == "h5" and cpg_policy is not None:
        kind = "matrix"
    assert_file_kind_exportable(kind, determination=determination)

    ext = "fastq.gz" if kind == "fastq" and local.suffix.lower() == ".gz" else None
    if kind == "fastq" and local.suffix.lower() != ".gz":
        ext = "fastq"
    _, obj_key = generate_uuid_object_key(study_code, kind, kind_ext=ext)
    staged_path = staging_dir / obj_key

    pol_version: Optional[str] = None
    if kind == "fastq":
        _, pt_sha = rewrite_fastq_file(local, staged_path)
    elif kind == "qc_json":
        _, pt_sha = sanitize_qc_json_file(local, staged_path, reject_unknown_keys=False)
    elif kind in {"h5", "matrix"}:
        pt_sha, pol_res = sanitize_h5_file(local, staged_path, cpg_policy=cpg_policy)
        pol_version = pol_res.policy_version if pol_res is not None else None
    elif kind == "manifest":
        _, pt_sha = sanitize_qc_json_file(local, staged_path, reject_unknown_keys=False)
    else:
        raise DeidExportError("file_kind_not_exportable")

    ct_sha: Optional[str] = None
    data_key_id: Optional[str] = None
    enc_manifest: Optional[EncryptedObjectManifest] = None
    upload_path = staged_path
    meta_sha = pt_sha

    if key_session is None and (kind == "fastq" or is_raw_read_file(local)) and is_production_storage_mode():
        raise StorageKeyProviderRequiredError(
            "Production mode requires an active key provider / G3 storage key session before uploading raw read files"
        )

    if key_session is not None:
        eff_subject = validate_patient_code(subject_code or study_code)
        eff_endpoint = str(storage_endpoint_name or "goliath-default-storage").strip()
        dk_id, dek = key_session.issue_key(
            storage_endpoint_name=eff_endpoint,
            object_key=obj_key,
            subject_code=eff_subject,
        )
        enc_path = staged_path.with_name(staged_path.name + ".enc")
        enc_res = encrypt_file_streaming(
            staged_path,
            enc_path,
            data_key=dek,
            data_key_id=dk_id,
            storage_endpoint_name=eff_endpoint,
            object_key=obj_key,
            subject_code=eff_subject,
            chunk_size=encrypt_chunk_size,
        )
        # Atomically replace staged plaintext with ciphertext so no plaintext
        # remains on disk and the filename extension matches the O14 file kind.
        enc_path.replace(staged_path)
        upload_path = staged_path
        ct_sha = enc_res.ciphertext_sha256
        pt_sha = enc_res.plaintext_sha256
        data_key_id = dk_id
        enc_manifest = build_encrypted_manifest(enc_res, file_kind=kind)
        meta_sha = ct_sha

    return (
        ExportedArtifact(
            object_key=obj_key,
            file_kind=kind,
            plaintext_sha256=pt_sha,
            ciphertext_sha256=ct_sha,
            provider_metadata=build_provider_object_metadata(meta_sha),
            output_path=upload_path,
            cpg_policy_version=pol_version,
        ),
        data_key_id,
        enc_manifest,
    )


def archive_sample(
    *,
    sample_dir: str | Path,
    sample_id: str,
    sample_destination: SampleDestinationLocation,
    mode: str = "full",
    reject_reason: Optional[str] = None,
    alignment_qc_path: Optional[str | Path] = None,
    project_path: Optional[str | Path] = None,
    resolved_config: Mapping[str, Any] | None = None,
    sample_root: str | Path | None = None,
    deid_mode: Optional[bool] = None,
    study_id: Optional[int] = None,
    study_code: Optional[str] = None,
    subject_code: Optional[str] = None,
    determination: Optional[DeidentificationDetermination] = None,
    cpg_policy: Optional[CpgMatrixPolicy] = None,
    active_dua: bool = True,
    gate_ledger: Optional[GateLedger] = None,
    audit_client: Any = None,
    worker_id: Optional[int] = None,
    identity_token: Optional[str] = None,
    node_execution_id: Optional[int] = None,
    grant: Optional[ScopedStorageGrant] = None,
    grant_broker: Optional[Callable[[str, Optional[str]], ScopedStorageGrant]] = None,
    storage_endpoint_name: Optional[str] = None,
    supports_object_lock: bool = False,
    object_lock_mode: Optional[str] = None,
    locked_until_utc: Optional[datetime] = None,
    key_session: Optional[StorageKeySession] = None,
    allow_local_dev_keys: bool = False,
    endpoint_policy: Optional[StorageEndpointConfig] = None,
    encrypt_chunk_size: int = DEFAULT_CHUNK_SIZE,
    stored_object_registrar: Optional[Callable[[dict[str, Any]], None]] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    if mode not in {"full", "qc_only"}:
        raise RuntimeError(f"archive mode must be 'full' or 'qc_only', got {mode!r}")
    sample_id = validate_sample_code(sample_id)
    if mode == "qc_only" and not reject_reason:
        reject_reason = "qc_failed"
    reject_reason = validate_reject_reason(reject_reason)

    sample_path = Path(sample_dir)
    if not sample_path.is_dir():
        raise RuntimeError(f"sampleDir not found: {sample_path}")
    _assert_no_alignment_files_in_dir(sample_path)
    root_path = Path(sample_root) if sample_root else None
    if root_path is not None:
        _assert_no_alignment_files_in_dir(root_path)

    settings = _settings_from_resolved(resolved_config)
    target = _target_from_model(sample_destination)
    uploaded: List[str] = []
    skipped: List[str] = []
    manifest_files: List[dict[str, Any]] = []

    entries: List[Tuple[Path, str]] = []
    for local, rel in _artifact_entries(
        sample_dir=sample_path,
        sample_id=sample_id,
        mode=mode,
        alignment_qc_path=alignment_qc_path,
        project_path=project_path,
        sample_root=root_path,
    ):
        if not local.is_file():
            continue
        if local.suffix == ".json" and any(local.name.endswith(s) for s in RAW_METRICS_SUFFIXES):
            continue
        entries.append((local, rel))

    has_raw_reads = any(is_raw_read_file(local) for local, _rel in entries)
    eff_key_session: Optional[StorageKeySession] = key_session
    owns_key_session = False
    if eff_key_session is None and has_raw_reads:
        if (
            (
                audit_client is not None
                and worker_id is not None
                and identity_token
                and node_execution_id is not None
                and node_execution_id > 0
                and hasattr(audit_client, "issue_storage_data_key")
                and hasattr(audit_client, "release_storage_data_key")
            )
            or allow_local_dev_keys
            or is_production_storage_mode()
        ):
            eff_key_session, owns_key_session = resolve_storage_key_session(
                key_session=key_session,
                audit_client=audit_client,
                worker_id=worker_id,
                identity_token=identity_token,
                node_execution_id=node_execution_id,
                allow_local_dev=allow_local_dev_keys,
            )
    elif eff_key_session is not None:
        eff_key_session, owns_key_session = resolve_storage_key_session(
            key_session=eff_key_session,
            allow_local_dev=allow_local_dev_keys,
        )

    use_deid = _is_deid_mode_enabled(deid_mode) or (
        determination is not None
        or cpg_policy is not None
        or gate_ledger is not None
        or eff_key_session is not None
    )

    try:
        if endpoint_policy is not None:
            real_data_flag = (
                os.environ.get("GOLIATH_ENV", "").strip().lower() == "production"
                or os.environ.get("GOLIATH_REAL_DATA_TARGET", "").strip() == "1"
            )
            if endpoint_policy.data_classification == "phi" or real_data_flag:
                assert_bucket_classification_routing(
                    endpoint_policy,
                    payload_class="phi_sample",
                    real_data=real_data_flag,
                )
        assert_phi_endpoint_encrypted(endpoint_policy, key_session=eff_key_session)
        if use_deid:
            eff_study_code = study_code or target.prefix.strip("/").split("/")[0] or "STUDY"
            eff_study_id = study_id if study_id is not None else 0
            eff_subject_code = validate_patient_code(subject_code or sample_id)
            eff_endpoint = _destination_endpoint_name(target, storage_endpoint_name)
            with tempfile.TemporaryDirectory(prefix="goliath-deid-archive-") as tmp_dir_str:
                staging_dir = Path(tmp_dir_str)
                deid_triples: List[
                    Tuple[ExportedArtifact, Optional[str], Optional[EncryptedObjectManifest]]
                ] = []
                for local, _rel in entries:
                    # Only export file kinds in the O14 catalog (drop uncataloged logs/tars).
                    try:
                        infer_file_kind(local)
                    except DeidExportError:
                        continue
                    deid_triples.append(
                        _prepare_deid_entry(
                            local=local,
                            study_code=eff_study_code,
                            staging_dir=staging_dir,
                            determination=determination,
                            cpg_policy=cpg_policy,
                            key_session=eff_key_session,
                            subject_code=eff_subject_code,
                            storage_endpoint_name=eff_endpoint,
                            encrypt_chunk_size=encrypt_chunk_size,
                        )
                    )

                deid_artifacts = [art for art, _dk, _mf in deid_triples]
                ledger = gate_ledger if gate_ledger is not None else GateLedger()
                intake = admit_intake_batch(
                    study_id=eff_study_id,
                    study_code=eff_study_code,
                    artifacts=deid_artifacts,
                    active_dua=active_dua,
                    determination=determination,
                    ledger=ledger,
                )
                if not intake.admitted:
                    raise DeidExportError(intake.reason_code)

                active_grant = _resolve_upload_grant(
                    target,
                    allowed_object_keys=[art.object_key for art in deid_artifacts],
                    grant=grant,
                    grant_broker=grant_broker,
                    audit_client=audit_client,
                    worker_id=worker_id,
                    identity_token=identity_token,
                    node_execution_id=node_execution_id,
                    storage_endpoint_name=eff_endpoint,
                    now=now,
                )
                clients = _CloudClients(
                    settings=settings,
                    grant=active_grant,
                    grant_broker=grant_broker,
                    now=now,
                )

                # In deid mode, object keys are already "<study_code>/<uuid4>.<ext>"; upload flat under root.
                file_base_root = (
                    Path(sample_destination.basePath)
                    if isinstance(sample_destination, FileSampleDestination)
                    else target.local_root
                )
                deid_target = UploadTarget(
                    scheme=target.scheme,
                    bucket=target.bucket,
                    container=target.container,
                    account=target.account,
                    prefix="",
                    local_root=file_base_root,
                    s3_dest=target.s3_dest,
                    azure_dest=target.azure_dest,
                )
                cpg_policy_versions: List[str] = []
                stored_objects: List[dict[str, Any]] = []
                for art, dk_id, enc_manifest in deid_triples:
                    upload_sha = art.ciphertext_sha256 or art.plaintext_sha256
                    did_upload, _ = _upload_one(
                        art.output_path,
                        art.object_key,
                        deid_target,
                        clients,
                        local_sha256=upload_sha,
                        provider_metadata=art.provider_metadata,
                        determination=determination,
                        enforce_deid=True,
                        audit_client=audit_client,
                        worker_id=worker_id,
                        identity_token=identity_token,
                        node_execution_id=node_execution_id,
                        storage_endpoint_name=eff_endpoint,
                        supports_object_lock=supports_object_lock,
                        object_lock_mode=object_lock_mode,
                        locked_until_utc=locked_until_utc,
                    )
                    if art.cpg_policy_version:
                        cpg_policy_versions.append(art.cpg_policy_version)
                    if did_upload:
                        uploaded.append(art.object_key)
                    else:
                        skipped.append(art.object_key)
                    record: dict[str, Any] = {
                        "object_key": art.object_key,
                        "subject_code": eff_subject_code,
                        "file_kind": art.file_kind,
                        "plaintext_sha256": art.plaintext_sha256,
                        "ciphertext_sha256": art.ciphertext_sha256,
                        "data_key_id": dk_id,
                        "size_bytes": art.output_path.stat().st_size,
                        "locked_until_utc": locked_until_utc.isoformat() if locked_until_utc else None,
                        "object_lock_mode": (
                            str(object_lock_mode or "GOVERNANCE").upper()
                            if supports_object_lock and locked_until_utc is not None
                            else "NONE"
                        ),
                    }
                    if enc_manifest is not None:
                        record["format_version"] = FORMAT_VERSION
                        record["chunk_size"] = enc_manifest.chunk_size
                        record["encryption_manifest"] = enc_manifest.to_dict()
                    stored_objects.append(record)
                    if stored_object_registrar is not None:
                        stored_object_registrar(record)

                return {
                    "sampleId": sample_id,
                    "archiveMode": mode,
                    "rejectReason": reject_reason,
                    "uploadedFiles": uploaded,
                    "skippedFiles": skipped,
                    "remotePrefix": eff_study_code,
                    "uploadedCount": len(uploaded),
                    "skippedCount": len(skipped),
                    "sampleArchived": True,
                    "archiveSkipped": False,
                    "skipReason": None,
                    "missingConfiguration": [],
                    "archiveManifestPath": None,
                    "intakeBatchId": intake.batch_id,
                    "gateRecordCount": len(intake.gate_records),
                    "cpgPolicyVersions": sorted(set(cpg_policy_versions)),
                    "storedObjects": stored_objects,
                }
    finally:
        if owns_key_session and eff_key_session is not None:
            eff_key_session.close()

    eff_endpoint = _destination_endpoint_name(target, storage_endpoint_name)
    active_grant = _resolve_upload_grant(
        target,
        allowed_object_keys=[_remote_key(target.prefix, rel) for _, rel in entries],
        grant=grant,
        grant_broker=grant_broker,
        audit_client=audit_client,
        worker_id=worker_id,
        identity_token=identity_token,
        node_execution_id=node_execution_id,
        storage_endpoint_name=eff_endpoint,
        now=now,
    )
    clients = _CloudClients(
        settings=settings,
        grant=active_grant,
        grant_broker=grant_broker,
        now=now,
    )

    def _do_one(item: Tuple[Path, str]) -> Tuple[str, bool, str, int]:
        local, rel = item
        did_upload, sha = _upload_one(
            local,
            rel,
            target,
            clients,
            audit_client=audit_client,
            worker_id=worker_id,
            identity_token=identity_token,
            node_execution_id=node_execution_id,
            storage_endpoint_name=eff_endpoint,
            supports_object_lock=supports_object_lock,
            object_lock_mode=object_lock_mode,
            locked_until_utc=locked_until_utc,
        )
        return rel, did_upload, sha, local.stat().st_size

    max_workers = settings.max_concurrency if settings.max_concurrency else 1
    if max_workers > 1 and len(entries) > 1:
        results: List[Tuple[str, bool, str, int]] = []
        with ThreadPoolExecutor(max_workers=min(max_workers, len(entries))) as pool:
            futs = [pool.submit(_do_one, e) for e in entries]
            for fut in as_completed(futs):
                results.append(fut.result())
        # Stable order by relative path
        results.sort(key=lambda r: r[0])
    else:
        results = [_do_one(e) for e in entries]

    for rel, did_upload, sha, size in results:
        manifest_files.append({"path": rel, "size": size, "sha256": sha})
        if did_upload:
            uploaded.append(rel)
        else:
            skipped.append(rel)

    archive_manifest = {
        "schema_name": "methylpipeline.sample_archive",
        "schema_version": "2.0.0",
        "sample_id": sample_id,
        "archive_mode": mode,
        "reject_reason": reject_reason if mode == "qc_only" else None,
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
        "remote_prefix": target.prefix,
        "files": manifest_files,
    }

    manifest_local = sample_path / "archive_manifest.json"
    manifest_local.write_text(json.dumps(archive_manifest, indent=2), encoding="utf-8")
    _upload_one(
        manifest_local,
        "archive_manifest.json",
        target,
        clients,
        audit_client=audit_client,
        worker_id=worker_id,
        identity_token=identity_token,
        node_execution_id=node_execution_id,
        storage_endpoint_name=eff_endpoint,
        supports_object_lock=supports_object_lock,
        object_lock_mode=object_lock_mode,
        locked_until_utc=locked_until_utc,
    )
    uploaded.append("archive_manifest.json")

    return {
        "sampleId": sample_id,
        "archiveMode": mode,
        "rejectReason": reject_reason,
        "uploadedFiles": uploaded,
        "skippedFiles": skipped,
        "remotePrefix": target.prefix,
        "uploadedCount": len(uploaded),
        "skippedCount": len(skipped),
        "sampleArchived": True,
        "archiveSkipped": False,
        "skipReason": None,
        "missingConfiguration": [],
        "archiveManifestPath": str(manifest_local),
    }


def _resolve_destination(input_json: Mapping[str, Any]) -> SampleDestinationLocation | None:
    adapter = TypeAdapter(SampleDestinationLocation)
    raw = input_json.get("sampleDestination") or input_json.get("h5Destination")
    if raw is None:
        return None
    return adapter.validate_python(raw)


def _archive_skip_no_destination(
    *,
    sample_id: str,
    mode: str,
    reject_reason: Optional[str] = None,
) -> dict[str, Any]:
    return {
        "sampleId": sample_id,
        "archiveMode": mode,
        "rejectReason": reject_reason,
        "uploadedFiles": [],
        "skippedFiles": [],
        "remotePrefix": "",
        "uploadedCount": 0,
        "skippedCount": 0,
        "sampleArchived": False,
        "archiveSkipped": True,
        "skipReason": "sample_destination_not_configured",
        "missingConfiguration": ["sampleDestination"],
        "archiveManifestPath": None,
    }


def archive_from_task_input(input_json: Mapping[str, Any]) -> dict[str, Any]:
    sample_dir = input_json.get("sampleDir")
    if not sample_dir:
        raise RuntimeError("sample.archive_sample requires sampleDir")
    sample_id = str(input_json.get("sampleId") or Path(str(sample_dir)).name)
    mode = str(input_json.get("mode") or input_json.get("archiveMode") or "full")
    destination = _resolve_destination(input_json)
    if destination is None:
        return _archive_skip_no_destination(
            sample_id=sample_id,
            mode=mode,
            reject_reason=input_json.get("rejectReason"),
        )
    resolved = input_json.get("resolvedConfig")
    return archive_sample(
        sample_dir=str(sample_dir),
        sample_id=sample_id,
        sample_destination=destination,
        mode=mode,
        reject_reason=input_json.get("rejectReason"),
        alignment_qc_path=input_json.get("alignmentQcPath") or input_json.get("qcPath"),
        project_path=input_json.get("projectPath") or input_json.get("project"),
        resolved_config=resolved if isinstance(resolved, Mapping) else None,
        sample_root=input_json.get("sampleRoot"),
    )


# Backward-compatible H5-only upload (flat keys under prefix; does not archive FASTQs/QC).
def _local_h5_files(sample_dir: Path, h5_files: Sequence[str] | None) -> List[Path]:
    if h5_files:
        paths = [sample_dir / name for name in h5_files]
        for path in paths:
            _assert_exportable_file(path, path.name)
    else:
        paths = sorted(sample_dir.glob(f"*{H5_SUFFIX}"))
    missing = [p for p in paths if not p.is_file()]
    if missing:
        raise RuntimeError(f"HDF5 files not found: {', '.join(str(p) for p in missing)}")
    return paths


def upload_h5_files(
    *,
    sample_dir: str | Path,
    h5_destination: SampleDestinationLocation,
    h5_files: Sequence[str] | None = None,
    resolved_config: Mapping[str, Any] | None = None,
    deid_mode: Optional[bool] = None,
    study_id: Optional[int] = None,
    study_code: Optional[str] = None,
    subject_code: Optional[str] = None,
    determination: Optional[DeidentificationDetermination] = None,
    cpg_policy: Optional[CpgMatrixPolicy] = None,
    active_dua: bool = True,
    gate_ledger: Optional[GateLedger] = None,
    audit_client: Any = None,
    worker_id: Optional[int] = None,
    identity_token: Optional[str] = None,
    node_execution_id: Optional[int] = None,
    grant: Optional[ScopedStorageGrant] = None,
    grant_broker: Optional[Callable[[str, Optional[str]], ScopedStorageGrant]] = None,
    storage_endpoint_name: Optional[str] = None,
    supports_object_lock: bool = False,
    object_lock_mode: Optional[str] = None,
    locked_until_utc: Optional[datetime] = None,
    key_session: Optional[LeaseBoundStorageKeySession] = None,
    encrypt_chunk_size: int = DEFAULT_CHUNK_SIZE,
    stored_object_registrar: Optional[Callable[[dict[str, Any]], None]] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Upload HDF5 files, applying O14/O8/O15, S5 SHA-256 + object lock, S3 grants, and S4 encryption."""
    sample_path = Path(sample_dir)
    local_files = _local_h5_files(sample_path, h5_files)
    settings = _settings_from_resolved(resolved_config)
    target = _target_from_model(h5_destination)
    uploaded: List[str] = []
    skipped: List[str] = []

    use_deid = _is_deid_mode_enabled(deid_mode) or (
        determination is not None
        or cpg_policy is not None
        or gate_ledger is not None
        or key_session is not None
    )

    if use_deid:
        eff_study_code = study_code or target.prefix.strip("/").split("/")[0] or "STUDY"
        eff_study_id = study_id if study_id is not None else 0
        eff_subject_code = validate_patient_code(subject_code or eff_study_code)
        eff_endpoint = _destination_endpoint_name(target, storage_endpoint_name)
        with tempfile.TemporaryDirectory(prefix="goliath-deid-h5-") as tmp_dir_str:
            staging_dir = Path(tmp_dir_str)
            artifact_triples: List[
                Tuple[ExportedArtifact, Optional[str], Optional[EncryptedObjectManifest]]
            ] = []
            for local in local_files:
                artifact_triples.append(
                    _prepare_deid_entry(
                        local=local,
                        study_code=eff_study_code,
                        staging_dir=staging_dir,
                        determination=determination,
                        cpg_policy=cpg_policy,
                        key_session=key_session,
                        subject_code=eff_subject_code,
                        storage_endpoint_name=eff_endpoint,
                        encrypt_chunk_size=encrypt_chunk_size,
                    )
                )
            artifacts = [art for art, _dk, _mf in artifact_triples]
            ledger = gate_ledger if gate_ledger is not None else GateLedger()
            intake = admit_intake_batch(
                study_id=eff_study_id,
                study_code=eff_study_code,
                artifacts=artifacts,
                active_dua=active_dua,
                determination=determination,
                ledger=ledger,
            )
            if not intake.admitted:
                raise DeidExportError(intake.reason_code)

            active_grant = _resolve_upload_grant(
                target,
                allowed_object_keys=[art.object_key for art in artifacts],
                grant=grant,
                grant_broker=grant_broker,
                audit_client=audit_client,
                worker_id=worker_id,
                identity_token=identity_token,
                node_execution_id=node_execution_id,
                storage_endpoint_name=eff_endpoint,
                now=now,
            )
            clients = _CloudClients(
                settings=settings,
                grant=active_grant,
                grant_broker=grant_broker,
                now=now,
            )

            file_base_root = (
                Path(h5_destination.basePath)
                if isinstance(h5_destination, FileSampleDestination)
                else target.local_root
            )
            deid_target = UploadTarget(
                scheme=target.scheme,
                bucket=target.bucket,
                container=target.container,
                account=target.account,
                prefix="",
                local_root=file_base_root,
                s3_dest=target.s3_dest,
                azure_dest=target.azure_dest,
            )
            policy_versions: List[str] = []
            stored_objects: List[dict[str, Any]] = []
            for art, dk_id, enc_manifest in artifact_triples:
                upload_sha = art.ciphertext_sha256 or art.plaintext_sha256
                did_upload, _ = _upload_one(
                    art.output_path,
                    art.object_key,
                    deid_target,
                    clients,
                    local_sha256=upload_sha,
                    provider_metadata=art.provider_metadata,
                    determination=determination,
                    enforce_deid=True,
                    audit_client=audit_client,
                    worker_id=worker_id,
                    identity_token=identity_token,
                    node_execution_id=node_execution_id,
                    storage_endpoint_name=eff_endpoint,
                    supports_object_lock=supports_object_lock,
                    object_lock_mode=object_lock_mode,
                    locked_until_utc=locked_until_utc,
                )
                if art.cpg_policy_version:
                    policy_versions.append(art.cpg_policy_version)
                if did_upload:
                    uploaded.append(art.object_key)
                else:
                    skipped.append(art.object_key)
                record: dict[str, Any] = {
                    "object_key": art.object_key,
                    "subject_code": eff_subject_code,
                    "file_kind": art.file_kind,
                    "plaintext_sha256": art.plaintext_sha256,
                    "ciphertext_sha256": art.ciphertext_sha256,
                    "data_key_id": dk_id,
                    "size_bytes": art.output_path.stat().st_size,
                    "locked_until_utc": locked_until_utc.isoformat() if locked_until_utc else None,
                    "object_lock_mode": (
                        str(object_lock_mode or "GOVERNANCE").upper()
                        if supports_object_lock and locked_until_utc is not None
                        else "NONE"
                    ),
                }
                if enc_manifest is not None:
                    record["format_version"] = FORMAT_VERSION
                    record["chunk_size"] = enc_manifest.chunk_size
                    record["encryption_manifest"] = enc_manifest.to_dict()
                stored_objects.append(record)
                if stored_object_registrar is not None:
                    stored_object_registrar(record)

            return {
                "uploadedFiles": uploaded,
                "skippedFiles": skipped,
                "remotePrefix": eff_study_code,
                "uploadedCount": len(uploaded),
                "skippedCount": len(skipped),
                "intakeBatchId": intake.batch_id,
                "gateRecordCount": len(intake.gate_records),
                "cpgPolicyVersions": sorted(set(policy_versions)),
                "storedObjects": stored_objects,
            }

    eff_endpoint = _destination_endpoint_name(target, storage_endpoint_name)
    active_grant = _resolve_upload_grant(
        target,
        allowed_object_keys=[_remote_key(target.prefix, p.name) for p in local_files],
        grant=grant,
        grant_broker=grant_broker,
        audit_client=audit_client,
        worker_id=worker_id,
        identity_token=identity_token,
        node_execution_id=node_execution_id,
        storage_endpoint_name=eff_endpoint,
        now=now,
    )
    clients = _CloudClients(
        settings=settings,
        grant=active_grant,
        grant_broker=grant_broker,
        now=now,
    )

    for local in local_files:
        rel = local.name
        did_upload, _ = _upload_one(
            local,
            rel,
            target,
            clients,
            audit_client=audit_client,
            worker_id=worker_id,
            identity_token=identity_token,
            node_execution_id=node_execution_id,
            storage_endpoint_name=eff_endpoint,
            supports_object_lock=supports_object_lock,
            object_lock_mode=object_lock_mode,
            locked_until_utc=locked_until_utc,
        )
        if did_upload:
            uploaded.append(rel)
        else:
            skipped.append(rel)

    return {
        "uploadedFiles": uploaded,
        "skippedFiles": skipped,
        "remotePrefix": target.prefix,
        "uploadedCount": len(uploaded),
        "skippedCount": len(skipped),
    }


def upload_h5_from_task_input(input_json: Mapping[str, Any]) -> dict[str, Any]:
    sample_dir = input_json.get("sampleDir")
    if not sample_dir:
        raise RuntimeError("sample.upload_h5 requires sampleDir")
    destination = _resolve_destination(input_json)
    if destination is None:
        raise RuntimeError("sample.upload_h5 requires sampleDestination")
    h5_files = input_json.get("h5Files")
    if isinstance(h5_files, str):
        h5_files = [h5_files]
    resolved = input_json.get("resolvedConfig")
    result = upload_h5_files(
        sample_dir=str(sample_dir),
        h5_destination=destination,
        h5_files=h5_files,
        resolved_config=resolved if isinstance(resolved, Mapping) else None,
    )
    result["sampleId"] = input_json.get("sampleId") or Path(str(sample_dir)).name
    return result


def upload_from_task_input(input_json: Mapping[str, Any]) -> dict[str, Any]:
    """Deprecated alias — use ``upload_h5_from_task_input`` for H5-only uploads."""
    return upload_h5_from_task_input(input_json)
