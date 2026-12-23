#!/usr/bin/env python3
"""Official resumable re-encryption CLI for legacy plaintext FASTQ objects (PR-F).

Default mode is strictly dry-run:
  Inventories ``omics/StoredObject`` rows per storage endpoint and study prefix,
  reporting counts and byte sizes ONLY. Never prints patient identifiers
  (``subject_code``), object keys, encryption keys, or credential values.

``--apply --endpoint <location_code> --study <study_code>``:
  Streams each legacy plaintext FASTQ object (up to ``--batch-size``) from S3
  into a ``0700`` temporary directory off ``/work``, encrypts it to ``GLTHENC1``
  through ``LeaseBoundStorageKeySession``, uploads ciphertext under a new UUID v4
  object key, reads it back to verify the ``GLTHENC1`` header and plaintext
  SHA-256 round trip, registers & verifies the new ``omics/StoredObject`` via
  existing SQL Meta methods (append-only ``stored_object_event`` ledger), and
  marks the legacy row ``SUPERSEDED``. Resumable and idempotent on rerun.

``--delete-plaintext --owner-approved --endpoint <location_code> --study <study_code>``:
  Separate, gated deletion step (off by default). Deletes plaintext originals
  ONLY for rows already ``SUPERSEDED`` by a ``VERIFIED`` encrypted replacement,
  respecting Object Lock / ``locked_until_utc``, and records deletion through
  ``omics_clinical.sp_stored_object_delete``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Mapping, Optional, cast

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (
    REPO_ROOT / "src",
    REPO_ROOT / "packages" / "methyldomain",
    REPO_ROOT / "packages" / "methylutils",
    REPO_ROOT / "workers",
):
    _ps = str(_p)
    if _ps not in sys.path:
        sys.path.insert(0, _ps)

from methyl_domain.storage_encryption import (
    DEFAULT_CHUNK_SIZE,
    MAGIC,
    LeaseBoundStorageKeySession,
    LocalDevStorageKeySession,
    StorageKeyProviderRequiredError,
    StorageKeySession,
    decrypt_file_streaming,
    encrypt_file_streaming,
    is_production_storage_mode,
)
from methyl_domain.storage_endpoint_policy import (
    StorageEndpointConfig,
    assert_bucket_classification_routing,
    resolve_ca_bundle_path,
    resolve_env_credentials_by_name,
    study_object_prefix,
    validate_endpoint_policy,
)
from methyl_worker.cloud_transfer import build_s3_client


class ReencryptionPolicyError(ValueError):
    """Raised when CLI flags, safety gates, or round-trip verification fail closed."""


@dataclass(frozen=True)
class _LegacyObjectRow:
    stored_object_id: int
    location_id: int
    location_code: str
    bucket: str
    object_key: str
    subject_code: str
    file_kind_code: str
    plaintext_sha256: str
    size_bytes: int
    locked_until_utc: Optional[datetime]
    object_lock_mode: str
    status: str
    key_provider_ref: Optional[str]


def _utc_now(now_utc: Optional[datetime] = None) -> datetime:
    if now_utc is None:
        return datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        return now_utc.replace(tzinfo=timezone.utc)
    return now_utc.astimezone(timezone.utc)


def _utc_iso(ts: datetime) -> str:
    return _utc_now(ts).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _extract_extension(object_key: str) -> str:
    name = object_key.rsplit("/", 1)[-1]
    lower = name.lower()
    for multi in (".fastq.gz", ".fq.gz", ".bam.gz", ".cram.gz"):
        if lower.endswith(multi):
            return multi
    if "." in name:
        return "." + name.rsplit(".", 1)[-1].lower()
    return ".fastq"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _download_s3_to_file(s3_client: Any, bucket: str, key: str, dest: Path) -> None:
    if hasattr(s3_client, "download_file"):
        s3_client.download_file(bucket, key, str(dest))
        return
    resp = s3_client.get_object(Bucket=bucket, Key=key)
    body = resp["Body"]
    with dest.open("wb") as fh:
        if hasattr(body, "read"):
            while True:
                chunk = body.read(1024 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
        else:
            fh.write(bytes(body))


def _upload_file_to_s3(
    s3_client: Any,
    src: Path,
    bucket: str,
    key: str,
    *,
    ciphertext_sha256: str,
) -> None:
    metadata = {
        "content-sha256": ciphertext_sha256,
        "format-version": "1",
    }
    if hasattr(s3_client, "upload_file"):
        s3_client.upload_file(
            str(src),
            bucket,
            key,
            ExtraArgs={"Metadata": metadata},
        )
        return
    s3_client.put_object(
        Bucket=bucket,
        Key=key,
        Body=src.read_bytes(),
        Metadata=metadata,
    )


def inventory_legacy_objects(
    conn: Any,
    *,
    endpoint: Optional[str] = None,
    study: Optional[str] = None,
    now_utc: Optional[datetime] = None,
) -> dict[str, Any]:
    """Read-only dry-run inventory grouped by storage endpoint and study prefix.

    Reports counts and total byte sizes ONLY — never patient identifiers,
    object keys, encryption keys, or credential values.
    """
    ts = _utc_now(now_utc)
    params: list[Any] = []
    where_clauses = ["so.file_kind_code = 'fastq'"]
    if endpoint:
        where_clauses.append("sl.location_code = %s")
        params.append(endpoint.strip())
    if study:
        where_clauses.append("split_part(so.object_key, '/', 1) = %s")
        params.append(study.strip())
    where_sql = " AND ".join(where_clauses)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT
              sl.location_code,
              split_part(so.object_key, '/', 1) AS study_code,
              COUNT(*) FILTER (
                WHERE so.status IN ('ACTIVE', 'VERIFIED')
                  AND (so.data_key_id IS NULL OR so.ciphertext_sha256 IS NULL)
              ) AS legacy_plaintext_count,
              COALESCE(SUM(so.size_bytes) FILTER (
                WHERE so.status IN ('ACTIVE', 'VERIFIED')
                  AND (so.data_key_id IS NULL OR so.ciphertext_sha256 IS NULL)
              ), 0) AS legacy_plaintext_bytes,
              COUNT(*) FILTER (
                WHERE so.status IN ('ACTIVE', 'VERIFIED')
                  AND so.data_key_id IS NOT NULL
                  AND so.ciphertext_sha256 IS NOT NULL
              ) AS encrypted_active_count,
              COUNT(*) FILTER (WHERE so.status = 'SUPERSEDED') AS superseded_count,
              COALESCE(SUM(so.size_bytes) FILTER (WHERE so.status = 'SUPERSEDED'), 0) AS superseded_bytes,
              COUNT(*) FILTER (
                WHERE so.status = 'SUPERSEDED'
                  AND so.locked_until_utc IS NOT NULL
                  AND so.locked_until_utc > %s
              ) AS superseded_locked_count,
              COUNT(*) FILTER (WHERE so.status = 'DELETED') AS deleted_count
            FROM omics_clinical.stored_object so
            JOIN omics_clinical.storage_location sl ON sl.id = so.location_id
            WHERE {where_sql}
            GROUP BY sl.location_code, split_part(so.object_key, '/', 1)
            ORDER BY sl.location_code, study_code
            """,
            [ts, *params],
        )
        rows = cur.fetchall()

    groups: list[dict[str, Any]] = []
    total_legacy = 0
    total_legacy_bytes = 0
    total_encrypted = 0
    total_superseded = 0
    total_deleted = 0
    for row in rows:
        item = {
            "endpoint": str(row[0]),
            "study_code": str(row[1]),
            "legacy_plaintext_count": int(row[2]),
            "legacy_plaintext_bytes": int(row[3]),
            "encrypted_active_count": int(row[4]),
            "superseded_count": int(row[5]),
            "superseded_bytes": int(row[6]),
            "superseded_locked_count": int(row[7]),
            "deleted_count": int(row[8]),
        }
        groups.append(item)
        total_legacy += item["legacy_plaintext_count"]
        total_legacy_bytes += item["legacy_plaintext_bytes"]
        total_encrypted += item["encrypted_active_count"]
        total_superseded += item["superseded_count"]
        total_deleted += item["deleted_count"]

    return {
        "mode": "dry-run",
        "timestamp_utc": _utc_iso(ts),
        "filters": {"endpoint": endpoint, "study": study},
        "totals": {
            "legacy_plaintext_count": total_legacy,
            "legacy_plaintext_bytes": total_legacy_bytes,
            "encrypted_active_count": total_encrypted,
            "superseded_count": total_superseded,
            "deleted_count": total_deleted,
        },
        "groups": groups,
        "ok": True,
    }


def _select_legacy_batch(
    conn: Any,
    *,
    endpoint: str,
    study: str,
    batch_size: int,
) -> list[_LegacyObjectRow]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
              so.id,
              so.location_id,
              sl.location_code,
              COALESCE(sl.bucket_or_share, ''),
              so.object_key,
              so.subject_code,
              so.file_kind_code,
              so.plaintext_sha256,
              so.size_bytes,
              so.locked_until_utc,
              so.object_lock_mode,
              so.status,
              sl.key_provider_ref
            FROM omics_clinical.stored_object so
            JOIN omics_clinical.storage_location sl ON sl.id = so.location_id
            WHERE sl.location_code = %s
              AND split_part(so.object_key, '/', 1) = %s
              AND so.file_kind_code = 'fastq'
              AND so.status IN ('ACTIVE', 'VERIFIED')
              AND (so.data_key_id IS NULL OR so.ciphertext_sha256 IS NULL)
            ORDER BY so.id ASC
            LIMIT %s
            """,
            (endpoint, study, batch_size),
        )
        return [
            _LegacyObjectRow(
                stored_object_id=int(r[0]),
                location_id=int(r[1]),
                location_code=str(r[2]),
                bucket=str(r[3]),
                object_key=str(r[4]),
                subject_code=str(r[5]),
                file_kind_code=str(r[6]),
                plaintext_sha256=str(r[7]).lower(),
                size_bytes=int(r[8]),
                locked_until_utc=r[9],
                object_lock_mode=str(r[10]),
                status=str(r[11]),
                key_provider_ref=str(r[12]) if r[12] is not None else None,
            )
            for r in cur.fetchall()
        ]


def _resolve_key_session(
    *,
    key_session: Optional[StorageKeySession],
    allow_local_dev_keys: bool,
    env: Optional[Mapping[str, str]],
) -> tuple[StorageKeySession, bool]:
    if key_session is not None:
        if isinstance(key_session, LocalDevStorageKeySession) and is_production_storage_mode(env):
            raise StorageKeyProviderRequiredError(
                "LocalDevStorageKeySession is forbidden in production / real-data mode; "
                "configure GoliathApp G3 key provider (OpenBao Transit)."
            )
        return key_session, False
    if is_production_storage_mode(env):
        raise StorageKeyProviderRequiredError(
            "Production mode requires an active LeaseBoundStorageKeySession backed by GoliathApp G3 key provider; "
            "refusing to run without production key provider."
        )
    if allow_local_dev_keys:
        return LocalDevStorageKeySession(env=env), True
    raise StorageKeyProviderRequiredError(
        "No active key_session provided. Supply a LeaseBoundStorageKeySession (production) "
        "or pass --allow-local-dev-keys in non-production environments only."
    )


def apply_reencryption(
    conn: Any,
    *,
    endpoint: str,
    study: str,
    s3_client: Any,
    bucket: Optional[str] = None,
    key_session: Optional[StorageKeySession] = None,
    allow_local_dev_keys: bool = False,
    key_provider_ref: Optional[str] = None,
    batch_size: int = 25,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    actor_user_id: Optional[int] = None,
    env: Optional[Mapping[str, str]] = None,
    now_utc: Optional[datetime] = None,
) -> dict[str, Any]:
    """Stream-encrypt legacy plaintext FASTQs to GLTHENC1 under new UUID keys and supersede legacy rows."""
    if not endpoint or not endpoint.strip():
        raise ReencryptionPolicyError("--apply requires an explicit --endpoint filter")
    if not study or not study.strip():
        raise ReencryptionPolicyError("--apply requires an explicit --study filter")
    if batch_size < 1:
        raise ReencryptionPolicyError("--batch-size must be >= 1")

    ts = _utc_now(now_utc)
    eff_session, owns_session = _resolve_key_session(
        key_session=key_session,
        allow_local_dev_keys=allow_local_dev_keys,
        env=env,
    )

    reencrypted_count = 0
    reencrypted_bytes = 0
    skipped_already_ciphertext = 0
    failed_count = 0

    try:
        candidates = _select_legacy_batch(
            conn,
            endpoint=endpoint.strip(),
            study=study.strip(),
            batch_size=batch_size,
        )
        for row in candidates:
            target_bucket = (bucket or row.bucket).strip()
            if not target_bucket:
                raise ReencryptionPolicyError(
                    f"Missing S3 bucket for endpoint {row.location_code!r}"
                )
            eff_kp_ref = (key_provider_ref or row.key_provider_ref or "openbao-transit-primary").strip()

            with tempfile.TemporaryDirectory(prefix="goliath-reenc-") as tmp_str:
                tmp_dir = Path(tmp_str)
                os.chmod(tmp_dir, 0o700)
                src_pt = tmp_dir / "legacy.fastq"
                enc_ct = tmp_dir / "reenc.fastq.enc"
                verify_ct = tmp_dir / "verify.fastq.enc"
                verify_pt = tmp_dir / "verify.fastq"

                _download_s3_to_file(s3_client, target_bucket, row.object_key, src_pt)

                with src_pt.open("rb") as fh:
                    header_magic = fh.read(len(MAGIC))
                if header_magic == MAGIC:
                    skipped_already_ciphertext += 1
                    continue

                observed_pt_sha = _sha256_file(src_pt)
                if observed_pt_sha != row.plaintext_sha256:
                    failed_count += 1
                    raise ReencryptionPolicyError(
                        f"Legacy plaintext SHA-256 mismatch before re-encryption for stored_object_id={row.stored_object_id}"
                    )

                ext = _extract_extension(row.object_key)
                new_key = f"{study.strip()}/{uuid.uuid4()}{ext}"

                data_key_id, dek = eff_session.issue_key(
                    storage_endpoint_name=row.location_code,
                    object_key=new_key,
                    subject_code=row.subject_code,
                )
                enc_res = encrypt_file_streaming(
                    src_pt,
                    enc_ct,
                    data_key=dek,
                    data_key_id=data_key_id,
                    storage_endpoint_name=row.location_code,
                    object_key=new_key,
                    subject_code=row.subject_code,
                    chunk_size=chunk_size,
                )
                ciphertext_size = enc_ct.stat().st_size

                _upload_file_to_s3(
                    s3_client,
                    enc_ct,
                    target_bucket,
                    new_key,
                    ciphertext_sha256=enc_res.ciphertext_sha256,
                )

                # Read back from S3 and verify GLTHENC1 header + plaintext SHA-256 round trip.
                _download_s3_to_file(s3_client, target_bucket, new_key, verify_ct)
                with verify_ct.open("rb") as fh:
                    if fh.read(len(MAGIC)) != MAGIC:
                        raise ReencryptionPolicyError(
                            f"Uploaded object failed GLTHENC1 header verification for stored_object_id={row.stored_object_id}"
                        )
                rel_dek = eff_session.release_key(
                    data_key_id=data_key_id,
                    storage_endpoint_name=row.location_code,
                    object_key=new_key,
                )
                dec_res = decrypt_file_streaming(
                    verify_ct,
                    verify_pt,
                    data_key=rel_dek,
                    expected_storage_endpoint_name=row.location_code,
                    expected_object_key=new_key,
                    expected_data_key_id=data_key_id,
                    expected_plaintext_sha256=row.plaintext_sha256,
                    expected_ciphertext_sha256=enc_res.ciphertext_sha256,
                )
                if _sha256_file(verify_pt) != row.plaintext_sha256 or dec_res.plaintext_sha256 != row.plaintext_sha256:
                    raise ReencryptionPolicyError(
                        f"Plaintext SHA-256 round-trip verification failed for stored_object_id={row.stored_object_id}"
                    )

                # Record in Meta omics/StoredObject via existing SQL methods (append-only ledger).
                step_ts = _utc_now(now_utc)
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT omics_clinical.sp_stored_object_register(
                          %s, %s, %s, %s, %s, %s, %s, %s::uuid, %s::timestamptz, %s, %s
                        )
                        """,
                        (
                            row.location_id,
                            new_key,
                            row.subject_code,
                            row.file_kind_code,
                            row.plaintext_sha256,
                            ciphertext_size,
                            enc_res.ciphertext_sha256,
                            data_key_id,
                            row.locked_until_utc,
                            row.object_lock_mode,
                            actor_user_id,
                        ),
                    )
                    new_obj_id = int(cur.fetchone()[0])

                    cur.execute(
                        """
                        SELECT verified, status, reason_code
                        FROM omics_clinical.sp_stored_object_verify(
                          %s, %s, %s, %s, NULL, %s, %s::timestamptz
                        )
                        """,
                        (
                            new_obj_id,
                            row.plaintext_sha256,
                            enc_res.ciphertext_sha256,
                            ciphertext_size,
                            actor_user_id,
                            step_ts,
                        ),
                    )
                    v_row = cur.fetchone()
                    if not v_row or not bool(v_row[0]):
                        raise ReencryptionPolicyError(
                            f"SQL sp_stored_object_verify failed for replacement stored_object_id={new_obj_id}"
                        )

                    cur.execute(
                        """
                        SELECT omics_clinical.sp_stored_object_mark_superseded(
                          %s, %s, %s, %s, %s::timestamptz
                        )
                        """,
                        (
                            row.stored_object_id,
                            new_obj_id,
                            eff_kp_ref,
                            actor_user_id,
                            step_ts,
                        ),
                    )
                conn.commit()
                reencrypted_count += 1
                reencrypted_bytes += row.size_bytes
    finally:
        if owns_session:
            eff_session.close()

    return {
        "mode": "apply",
        "timestamp_utc": _utc_iso(ts),
        "endpoint": endpoint.strip(),
        "study_code": study.strip(),
        "batch_size": batch_size,
        "reencrypted_count": reencrypted_count,
        "reencrypted_bytes": reencrypted_bytes,
        "skipped_already_ciphertext_count": skipped_already_ciphertext,
        "failed_count": failed_count,
        "ok": True,
    }


def delete_superseded_plaintext(
    conn: Any,
    *,
    endpoint: str,
    study: str,
    s3_client: Any,
    owner_approved: bool,
    bucket: Optional[str] = None,
    batch_size: int = 25,
    actor_user_id: Optional[int] = None,
    now_utc: Optional[datetime] = None,
) -> dict[str, Any]:
    """Separate, owner-approved deletion of SUPERSEDED legacy plaintext objects after verify."""
    if not owner_approved:
        raise ReencryptionPolicyError(
            "--delete-plaintext requires explicit --owner-approved confirmation; refusing deletion."
        )
    if not endpoint or not endpoint.strip():
        raise ReencryptionPolicyError("--delete-plaintext requires an explicit --endpoint filter")
    if not study or not study.strip():
        raise ReencryptionPolicyError("--delete-plaintext requires an explicit --study filter")
    if batch_size < 1:
        raise ReencryptionPolicyError("--batch-size must be >= 1")

    ts = _utc_now(now_utc)
    deleted_count = 0
    deleted_bytes = 0
    skipped_locked_count = 0
    skipped_unverified_count = 0

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
              legacy.id,
              COALESCE(sl.bucket_or_share, ''),
              legacy.object_key,
              legacy.size_bytes,
              legacy.locked_until_utc,
              repl.status,
              repl.data_key_id IS NOT NULL AND repl.ciphertext_sha256 IS NOT NULL AS repl_encrypted
            FROM omics_clinical.stored_object legacy
            JOIN omics_clinical.storage_location sl ON sl.id = legacy.location_id
            LEFT JOIN omics_clinical.stored_object repl ON repl.id = legacy.superseded_by_object_id
            WHERE sl.location_code = %s
              AND split_part(legacy.object_key, '/', 1) = %s
              AND legacy.file_kind_code = 'fastq'
              AND legacy.status = 'SUPERSEDED'
            ORDER BY legacy.id ASC
            LIMIT %s
            """,
            (endpoint.strip(), study.strip(), batch_size),
        )
        rows = cur.fetchall()

    for row in rows:
        legacy_id = int(row[0])
        target_bucket = (bucket or str(row[1])).strip()
        legacy_key = str(row[2])
        size_bytes = int(row[3])
        locked_until = row[4]
        repl_status = str(row[5] or "")
        repl_encrypted = bool(row[6])

        if repl_status != "VERIFIED" or not repl_encrypted:
            skipped_unverified_count += 1
            continue

        if locked_until is not None and _utc_now(locked_until) > ts:
            skipped_locked_count += 1
            continue

        s3_client.delete_object(Bucket=target_bucket, Key=legacy_key)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT omics_clinical.sp_stored_object_delete(
                  %s, %s, 'legacy_plaintext_reencrypted_delete', %s::timestamptz
                )
                """,
                (legacy_id, actor_user_id, ts),
            )
        conn.commit()
        deleted_count += 1
        deleted_bytes += size_bytes

    return {
        "mode": "delete-plaintext",
        "timestamp_utc": _utc_iso(ts),
        "endpoint": endpoint.strip(),
        "study_code": study.strip(),
        "batch_size": batch_size,
        "deleted_count": deleted_count,
        "deleted_bytes": deleted_bytes,
        "skipped_locked_count": skipped_locked_count,
        "skipped_unverified_count": skipped_unverified_count,
        "ok": True,
    }


def _connect_pg_from_env() -> Any:
    import psycopg

    sslmode = os.environ.get("PGSSLMODE", "verify-full").strip()
    if sslmode not in ("verify-full", "verify-ca"):
        raise ReencryptionPolicyError(
            f"Refusing non-verified PGSSLMODE={sslmode!r}; require verify-full or verify-ca"
        )
    return psycopg.connect(
        host=os.environ.get("PGHOST", "127.0.0.1"),
        port=int(os.environ.get("PGPORT", "5432")),
        user=os.environ.get("PGUSER", "postgres"),
        password=os.environ.get("PGPASSWORD", ""),
        dbname=os.environ.get("PGDATABASE", ""),
        sslmode=sslmode,
        sslrootcert=os.environ.get("PGSSLROOTCERT") or None,
    )


def _load_endpoint_s3_client(conn: Any, endpoint_code: str, env: Mapping[str, str]) -> tuple[Any, str, Optional[str]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
              sl.location_code,
              sv.vendor_code,
              sl.endpoint,
              sl.bucket_or_share,
              COALESCE(sl.region, 'us-east-1'),
              sl.addressing_style,
              sl.data_classification,
              sl.require_client_side_encryption,
              sl.key_provider_ref,
              sl.credential_env_prefix,
              sl.ca_bundle_env_var,
              sl.study_prefix_template
            FROM omics_clinical.storage_location sl
            JOIN omics_clinical.storage_vendor sv ON sv.id = sl.vendor_id
            WHERE sl.location_code = %s AND sl.status = 'ACTIVE'
            """,
            (endpoint_code,),
        )
        r = cur.fetchone()
    if r is None:
        raise ReencryptionPolicyError(f"Active storage_location not found: {endpoint_code!r}")

    prefix = str(r[9] or "QNAP_S3").strip()
    raw_style = str(r[5]).strip().lower()
    if raw_style not in ("path", "virtual"):
        raise ReencryptionPolicyError(f"Invalid addressing_style on storage_location: {raw_style!r}")
    raw_class = str(r[6]).strip().lower()
    if raw_class not in ("phi", "deidentified", "non_phi"):
        raise ReencryptionPolicyError(f"Invalid data_classification on storage_location: {raw_class!r}")
    cfg = StorageEndpointConfig(
        location_code=str(r[0]),
        vendor=str(r[1]),
        endpoint_url=str(r[2]),
        bucket=str(r[3]),
        region=str(r[4]),
        addressing_style=cast(Literal["path", "virtual"], raw_style),
        data_classification=cast(Literal["phi", "deidentified", "non_phi"], raw_class),
        require_client_side_encryption=bool(r[7]),
        key_provider_ref=str(r[8]) if r[8] else None,
        access_key_env_var=f"{prefix}_ACCESS_KEY_ID",
        secret_key_env_var=f"{prefix}_SECRET_ACCESS_KEY",
        credentials_file_env_var=f"{prefix}_CREDENTIALS_FILE",
        ca_bundle_env_var=str(r[10]) if r[10] else None,
        study_prefix_template=str(r[11] or "{study_code}/"),
    )
    validate_endpoint_policy(cfg)
    assert_bucket_classification_routing(
        cfg,
        payload_class="phi_sample",
        real_data=(cfg.data_classification == "phi"),
    )
    study_object_prefix(cfg, "TST01")
    ca_bundle = resolve_ca_bundle_path(cfg, env=env)
    creds = resolve_env_credentials_by_name(cfg, env=env)
    client = build_s3_client(
        credentials=creds,
        region=cfg.region,
        endpoint_url=cfg.endpoint_url,
        ca_bundle=ca_bundle,
        addressing_style=cfg.addressing_style,
    )
    return client, cfg.bucket, cfg.key_provider_ref


def _parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Resumable re-encryption of legacy plaintext FASTQ omics/StoredObject records (dry-run default)."
    )
    p.add_argument("--endpoint", default=None, help="omics/StorageLocation location_code filter (required for --apply / --delete-plaintext).")
    p.add_argument("--study", default=None, help="Study code prefix filter (required for --apply / --delete-plaintext).")
    p.add_argument("--apply", action="store_true", help="Encrypt legacy plaintext objects to GLTHENC1 under new UUID keys and mark legacy rows SUPERSEDED.")
    p.add_argument("--delete-plaintext", action="store_true", help="Separate gated step: delete SUPERSEDED plaintext originals after verify (requires --owner-approved).")
    p.add_argument("--owner-approved", action="store_true", help="Explicit owner approval required for --delete-plaintext.")
    p.add_argument("--batch-size", type=int, default=25, help="Maximum objects to process per invocation (default: 25).")
    p.add_argument("--allow-local-dev-keys", action="store_true", help="NON-PRODUCTION ONLY: allow ephemeral LocalDevStorageKeySession.")
    return p.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = _parse_args(argv)
    if args.apply and args.delete_plaintext:
        raise ReencryptionPolicyError("Run --apply and --delete-plaintext as separate steps, never together.")

    with _connect_pg_from_env() as conn:
        if not args.apply and not args.delete_plaintext:
            report = inventory_legacy_objects(conn, endpoint=args.endpoint, study=args.study)
        elif args.apply:
            if not args.endpoint or not args.study:
                raise ReencryptionPolicyError("--apply requires explicit --endpoint and --study filters")
            s3_client, bucket, kp_ref = _load_endpoint_s3_client(conn, args.endpoint, os.environ)
            report = apply_reencryption(
                conn,
                endpoint=args.endpoint,
                study=args.study,
                s3_client=s3_client,
                bucket=bucket,
                allow_local_dev_keys=args.allow_local_dev_keys,
                key_provider_ref=kp_ref,
                batch_size=args.batch_size,
                env=os.environ,
            )
        else:
            if not args.owner_approved:
                raise ReencryptionPolicyError("--delete-plaintext requires --owner-approved")
            if not args.endpoint or not args.study:
                raise ReencryptionPolicyError("--delete-plaintext requires explicit --endpoint and --study filters")
            s3_client, bucket, _ = _load_endpoint_s3_client(conn, args.endpoint, os.environ)
            report = delete_superseded_plaintext(
                conn,
                endpoint=args.endpoint,
                study=args.study,
                s3_client=s3_client,
                owner_approved=args.owner_approved,
                bucket=bucket,
                batch_size=args.batch_size,
            )

    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
