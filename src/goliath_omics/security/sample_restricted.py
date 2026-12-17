"""GoliathApp G1 encrypted write/read and idempotent migration for ``omics/Sample`` restricted fields.

Restricted fields on ``omics/Sample``:
  * ``sample_name`` (lab-supplied free label; may embed MRN/initials)
  * ``age`` (age quasi-identifier)
  * ``height`` (anthropometric quasi-identifier)
  * ``weight`` (anthropometric quasi-identifier)
  * ``extras`` (unstructured free-form JSONB that may carry notes/dates/identifiers)

All cryptography, DEK wrapping/unwrapping, ``$goliath_enc=v1`` AES-256-GCM envelopes,
authorization (``portal.sp_session_can_decrypt_restricted``), and O19 crypto-shredding
are delegated strictly to ``goliath_app.security.meta_fields``.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
import sys
from typing import Any, Mapping, Optional, Sequence

from goliath_app.security.envelope import is_encrypted_envelope
from goliath_app.security.key_providers import KeyProvider, KeyProviderSecurityError
from goliath_app.security.meta_fields import (
    meta_obj_get_decrypted,
    meta_obj_update_encrypted,
)
from goliath_app.security.providers import key_provider_from_env
import psycopg

from .migration import (
    _build_conn_kwargs,
    _count_ledger_verify_failures,
    _parse_document,
    _query_rows,
    _read_session_token,
    _resolve_active_scope_id,
)
from .restricted_writes import UNSET, assert_key_provider_allowed_for_env

SAMPLE_CLASS_NAME = "omics/Sample"
SEQUENCING_RUN_CLASS_NAME = "omics/SequencingRun"
ALIGNMENT_RESULT_CLASS_NAME = "omics/AlignmentResult"

SAMPLE_RESTRICTED_FIELDS: frozenset[str] = frozenset(
    {"sample_name", "age", "height", "weight", "extras"}
)


@dataclass(frozen=True)
class SampleRestrictedMigrationReport:
    timestamp_utc: str
    mode: str
    samples_with_plaintext_before: int
    live_meta_unencrypted_before: int
    duplicate_run_sample_name_before: int
    duplicate_alignment_sample_name_before: int
    samples_migrated: int
    live_meta_rows_migrated: int
    duplicate_runs_consolidated: int
    duplicate_alignments_consolidated: int
    samples_with_plaintext_after: int
    live_meta_unencrypted_after: int
    duplicate_run_sample_name_after: int
    duplicate_alignment_sample_name_after: int
    remaining_meta_history_plaintext_rows: int
    remaining_record_history_plaintext_rows: int
    ledger_verify_failures: int
    migrated_sample_ids: list[int]
    migrated_meta_obj_ids: list[int]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _normalize_optional_int(value: Any, field_name: str) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer or None")
    return value


def ensure_sample_meta_object_scoped(
    conn: Any,
    sample_id: int,
    active_scope_id: int,
) -> tuple[str, int, str]:
    """Ensure ``portal."Samples"`` row has a mirrored, scoped ``omics/Sample`` Meta object.

    Returns ``(sample_code, meta_object_id, subject_ref)`` where ``subject_ref`` is the
    parent patient's O22 code (``portal."Patients"."Name"``) so HIPAA O19
    ``ShredSubject`` destroys Sample DEKs alongside Patient DEKs.
    """
    rows = _query_rows(
        conn,
        """
        SELECT s."SampleCode", s."MetaObjectID", p."Name"
        FROM portal."Samples" s
        JOIN portal."Patients" p ON p."ID" = s."PatientID"
        WHERE s."ID" = %s
        """,
        (sample_id,),
    )
    if not rows:
        raise LookupError(f"sample {sample_id} not found")
    sample_code_raw, meta_obj_raw, patient_code_raw = rows[0]
    sample_code = str(sample_code_raw)
    subject_ref = str(patient_code_raw) if patient_code_raw else sample_code

    if meta_obj_raw is None:
        mirrored = _query_rows(
            conn,
            "SELECT omics_clinical.sp_meta_mirror_sample(%s)",
            (sample_id,),
        )
        meta_obj_id = int(mirrored[0][0])
    else:
        meta_obj_id = int(meta_obj_raw)

    _query_rows(
        conn,
        """
        INSERT INTO portal."ScopedMetaObjects" ("ObjID", "ScopeID")
        VALUES (%s, %s)
        ON CONFLICT ("ObjID") DO NOTHING
        """,
        (meta_obj_id, active_scope_id),
    )
    return sample_code, meta_obj_id, subject_ref


def write_sample_restricted_fields(
    conn: Any,
    session_token: str,
    sample_id: int,
    *,
    sample_name: Any = UNSET,
    age: Any = UNSET,
    height: Any = UNSET,
    weight: Any = UNSET,
    extras: Any = UNSET,
    key_provider: Optional[KeyProvider] = None,
    provider_ref: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> int:
    """Encrypt and write ``omics/Sample`` restricted fields via GoliathApp G1.

    Fails closed if no valid ``KeyProvider`` / KEK is configured or if
    ``LocalKeyProvider`` is attempted in production.
    """
    updates: dict[str, Any] = {}
    if sample_name is not UNSET:
        if sample_name is not None and not isinstance(sample_name, str):
            raise ValueError("sample_name must be a string or None")
        updates["sample_name"] = sample_name.strip() or None if isinstance(sample_name, str) else None
    if age is not UNSET:
        updates["age"] = _normalize_optional_int(age, "age")
    if height is not UNSET:
        updates["height"] = _normalize_optional_int(height, "height")
    if weight is not UNSET:
        updates["weight"] = _normalize_optional_int(weight, "weight")
    if extras is not UNSET:
        if extras is not None and not isinstance(extras, dict):
            raise ValueError("extras must be a dict or None")
        updates["extras"] = dict(extras) if extras is not None else None

    needs_encryption = any(v is not None for v in updates.values())
    resolved_provider: Optional[KeyProvider] = key_provider
    if needs_encryption:
        if resolved_provider is None:
            resolved_provider = key_provider_from_env(env)
            if resolved_provider is None:
                raise KeyProviderSecurityError("no KeyProvider available for sample restricted field encryption")
        assert_key_provider_allowed_for_env(resolved_provider, env)
    elif resolved_provider is not None:
        assert_key_provider_allowed_for_env(resolved_provider, env)

    active_scope_id = _resolve_active_scope_id(conn, session_token)
    _sample_code, meta_obj_id, subject_ref = ensure_sample_meta_object_scoped(
        conn, sample_id, active_scope_id
    )

    doc_rows = _query_rows(
        conn,
        "SELECT document FROM portal.sp_session_meta_obj_get(%s, %s)",
        (session_token, meta_obj_id),
    )
    if not doc_rows:
        raise LookupError(f"meta object {meta_obj_id} for sample {sample_id} not found")
    merged_doc = _parse_document(doc_rows[0][0])

    for k, v in updates.items():
        merged_doc[k] = v

    meta_obj_update_encrypted(
        conn,
        session_token,
        meta_obj_id,
        merged_doc,
        key_provider=resolved_provider,
        subject_ref=subject_ref,
        provider_ref=provider_ref,
        env=env,
    )
    return meta_obj_id


def read_sample_meta_decrypted(
    conn: Any,
    session_token: str,
    meta_obj_id: int,
    *,
    key_provider: Optional[KeyProvider] = None,
    env: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    """Read an ``omics/Sample`` Meta object through GoliathApp's sanctioned G1 decrypt path.

    Callers without ``meta.restricted.read`` receive ``[REDACTED]`` without touching keys.
    Shredded DEKs return ``[SHREDDED]``.
    """
    if key_provider is not None:
        assert_key_provider_allowed_for_env(key_provider, env)
    return meta_obj_get_decrypted(
        conn,
        session_token,
        meta_obj_id,
        key_provider=key_provider,
        env=env,
    )


def _find_unencrypted_sample_meta_rows(
    conn: Any,
    session_token: str,
) -> tuple[list[int], int]:
    rows = _query_rows(
        conn,
        "SELECT source_table, record_id, obj_id, field_name "
        "FROM portal.sp_session_find_unencrypted_restricted_rows(%s, %s)",
        (session_token, SAMPLE_CLASS_NAME),
    )
    live_ids: set[int] = set()
    history_records: set[int] = set()
    for source_table, record_id, obj_id, _field_name in rows:
        src = str(source_table)
        if src == "Meta.ObjValues":
            live_ids.add(int(obj_id))
        elif src == "Meta.ObjValuesHistory":
            history_records.add(int(record_id))
    return sorted(live_ids), len(history_records)


def _count_record_history_sample_plaintext(conn: Any) -> int:
    rows = _query_rows(
        conn,
        """
        SELECT count(*)
        FROM omics_clinical.record_history
        WHERE table_name = 'portal.Samples'
          AND (
            (before_doc IS NOT NULL AND (
              (before_doc ? 'SampleName' AND jsonb_typeof(before_doc -> 'SampleName') <> 'null')
              OR (before_doc ? 'Age' AND jsonb_typeof(before_doc -> 'Age') <> 'null')
              OR (before_doc ? 'Height' AND jsonb_typeof(before_doc -> 'Height') <> 'null')
              OR (before_doc ? 'Weight' AND jsonb_typeof(before_doc -> 'Weight') <> 'null')
              OR (before_doc ? 'Extras' AND jsonb_typeof(before_doc -> 'Extras') <> 'null')
            ))
            OR
            (after_doc IS NOT NULL AND (
              (after_doc ? 'SampleName' AND jsonb_typeof(after_doc -> 'SampleName') <> 'null')
              OR (after_doc ? 'Age' AND jsonb_typeof(after_doc -> 'Age') <> 'null')
              OR (after_doc ? 'Height' AND jsonb_typeof(after_doc -> 'Height') <> 'null')
              OR (after_doc ? 'Weight' AND jsonb_typeof(after_doc -> 'Weight') <> 'null')
              OR (after_doc ? 'Extras' AND jsonb_typeof(after_doc -> 'Extras') <> 'null')
            ))
          )
        """,
    )
    return int(rows[0][0]) if rows else 0


def _find_duplicate_sample_name_objects(conn: Any, class_name: str) -> list[tuple[int, dict[str, Any]]]:
    rows = _query_rows(
        conn,
        """
        SELECT v."ObjID", v."Data"
        FROM "Meta"."ObjValues" v
        JOIN "Meta"."Classes" c ON c."ID" = v."ClassID"
        WHERE c."Name" = %s
          AND v."Data" ? 'sample_name'
          AND jsonb_typeof(v."Data" -> 'sample_name') <> 'null'
        ORDER BY v."ObjID"
        """,
        (class_name,),
    )
    return [(int(obj_id), _parse_document(data)) for obj_id, data in rows]


def _resolve_sample_code_for_run_doc(conn: Any, doc: Mapping[str, Any]) -> Optional[str]:
    existing = doc.get("sample_code")
    if isinstance(existing, str) and existing.strip():
        return existing.strip()
    sample_id_raw = doc.get("sample_id")
    if sample_id_raw is not None:
        try:
            sid = int(sample_id_raw)
        except (TypeError, ValueError):
            sid = None
        if sid is not None:
            rows = _query_rows(
                conn,
                'SELECT "SampleCode" FROM portal."Samples" WHERE "ID" = %s LIMIT 1',
                (sid,),
            )
            if rows and rows[0][0]:
                return str(rows[0][0])
    return None


def _consolidate_duplicate_sample_name_class(
    conn: Any,
    class_name: str,
) -> int:
    """Backfill ``sample_code`` and clear deprecated ``sample_name`` on run/alignment objects."""
    rows = _find_duplicate_sample_name_objects(conn, class_name)
    if not rows:
        return 0
    cls_rows = _query_rows(
        conn,
        'SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = %s LIMIT 1',
        (class_name,),
    )
    if not cls_rows:
        return 0
    class_id = int(cls_rows[0][0])

    consolidated = 0
    for obj_id, doc in rows:
        sample_code = _resolve_sample_code_for_run_doc(conn, doc)
        updated = dict(doc)
        if sample_code is not None:
            updated["sample_code"] = sample_code
        updated["sample_name"] = None
        _query_rows(
            conn,
            'UPDATE "Meta"."ObjValues" SET "Data" = %s::jsonb WHERE "ObjID" = %s AND "ClassID" = %s',
            (json.dumps(updated), obj_id, class_id),
        )
        consolidated += 1
    return consolidated


def migrate_sample_restricted_fields(
    conn: Any,
    session_token: str,
    *,
    apply: bool = False,
    key_provider: Optional[KeyProvider] = None,
    provider_ref: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    require_key_provider_on_dry_run: bool = False,
) -> SampleRestrictedMigrationReport:
    """Inspect or apply idempotent G1 encryption migration for ``portal."Samples"`` and
    consolidate deprecated duplicate ``sample_name`` on ``omics/SequencingRun`` and
    ``omics/AlignmentResult``.

    * Fails closed if plaintext Sample rows exist and no valid ``KeyProvider`` / KEK is
      available (or if ``LocalKeyProvider`` is attempted in production).
    * Never deletes or scrubs ``"Meta"."ObjValuesHistory"`` or
      ``omics_clinical.record_history``.
    """
    active_scope_id = _resolve_active_scope_id(conn, session_token)

    sample_rows = _query_rows(
        conn,
        """
        SELECT "ID", "SampleCode", "MetaObjectID", "SampleName", "Age", "Height", "Weight", "Extras"
        FROM portal."Samples"
        WHERE "SampleName" IS NOT NULL
           OR "Age" IS NOT NULL
           OR "Height" IS NOT NULL
           OR "Weight" IS NOT NULL
           OR "Extras" IS NOT NULL
        ORDER BY "ID"
        """,
    )
    live_meta_before, history_meta_count = _find_unencrypted_sample_meta_rows(conn, session_token)
    record_history_count = _count_record_history_sample_plaintext(conn)
    dup_runs_before = _find_duplicate_sample_name_objects(conn, SEQUENCING_RUN_CLASS_NAME)
    dup_aligns_before = _find_duplicate_sample_name_objects(conn, ALIGNMENT_RESULT_CLASS_NAME)

    samples_before = len(sample_rows)
    live_meta_count_before = len(live_meta_before)
    has_encrypt_work = samples_before > 0 or live_meta_count_before > 0

    resolved_provider: Optional[KeyProvider] = key_provider
    if (apply and has_encrypt_work) or require_key_provider_on_dry_run:
        if resolved_provider is None:
            resolved_provider = key_provider_from_env(env)
        if resolved_provider is None:
            raise KeyProviderSecurityError(
                "no KeyProvider available; refusing to migrate sample restricted fields"
            )
    if resolved_provider is not None:
        assert_key_provider_allowed_for_env(resolved_provider, env)

    if not apply:
        return SampleRestrictedMigrationReport(
            timestamp_utc=datetime.now(timezone.utc).isoformat(),
            mode="dry-run",
            samples_with_plaintext_before=samples_before,
            live_meta_unencrypted_before=live_meta_count_before,
            duplicate_run_sample_name_before=len(dup_runs_before),
            duplicate_alignment_sample_name_before=len(dup_aligns_before),
            samples_migrated=0,
            live_meta_rows_migrated=0,
            duplicate_runs_consolidated=0,
            duplicate_alignments_consolidated=0,
            samples_with_plaintext_after=samples_before,
            live_meta_unencrypted_after=live_meta_count_before,
            duplicate_run_sample_name_after=len(dup_runs_before),
            duplicate_alignment_sample_name_after=len(dup_aligns_before),
            remaining_meta_history_plaintext_rows=history_meta_count,
            remaining_record_history_plaintext_rows=record_history_count,
            ledger_verify_failures=_count_ledger_verify_failures(conn),
            migrated_sample_ids=[],
            migrated_meta_obj_ids=[],
        )

    migrated_sample_ids: list[int] = []
    migrated_meta_obj_ids: list[int] = []
    handled_obj_ids: set[int] = set()

    for (
        sample_id_raw,
        _sample_code_raw,
        _meta_obj_raw,
        sample_name_raw,
        age_raw,
        height_raw,
        weight_raw,
        extras_raw,
    ) in sample_rows:
        sample_id = int(sample_id_raw)
        _sample_code, meta_obj_id, subject_ref = ensure_sample_meta_object_scoped(
            conn, sample_id, active_scope_id
        )
        doc_rows = _query_rows(
            conn,
            "SELECT document FROM portal.sp_session_meta_obj_get(%s, %s)",
            (session_token, meta_obj_id),
        )
        if not doc_rows:
            raise LookupError(f"meta object {meta_obj_id} for sample {sample_id} not found")
        merged_doc = _parse_document(doc_rows[0][0])

        if sample_name_raw is not None and not is_encrypted_envelope(merged_doc.get("sample_name")):
            merged_doc["sample_name"] = str(sample_name_raw)
        if age_raw is not None and not is_encrypted_envelope(merged_doc.get("age")):
            merged_doc["age"] = int(age_raw)
        if height_raw is not None and not is_encrypted_envelope(merged_doc.get("height")):
            merged_doc["height"] = int(height_raw)
        if weight_raw is not None and not is_encrypted_envelope(merged_doc.get("weight")):
            merged_doc["weight"] = int(weight_raw)
        if extras_raw is not None and not is_encrypted_envelope(merged_doc.get("extras")):
            merged_doc["extras"] = _parse_document(extras_raw)

        meta_obj_update_encrypted(
            conn,
            session_token,
            meta_obj_id,
            merged_doc,
            key_provider=resolved_provider,
            subject_ref=subject_ref,
            provider_ref=provider_ref,
            env=env,
        )
        _query_rows(
            conn,
            'UPDATE portal."Samples" '
            'SET "SampleName" = NULL, "Age" = NULL, "Height" = NULL, "Weight" = NULL, "Extras" = NULL '
            'WHERE "ID" = %s',
            (sample_id,),
        )
        migrated_sample_ids.append(sample_id)
        handled_obj_ids.add(meta_obj_id)

    for obj_id in live_meta_before:
        if obj_id in handled_obj_ids:
            continue
        doc_rows = _query_rows(
            conn,
            "SELECT document FROM portal.sp_session_meta_obj_get(%s, %s)",
            (session_token, obj_id),
        )
        if not doc_rows:
            raise LookupError(f"meta object {obj_id} not found")
        merged_doc = _parse_document(doc_rows[0][0])
        ref_rows = _query_rows(
            conn,
            """
            SELECT p."Name"
            FROM portal."Samples" s
            JOIN portal."Patients" p ON p."ID" = s."PatientID"
            WHERE s."MetaObjectID" = %s
            LIMIT 1
            """,
            (obj_id,),
        )
        subject_ref = str(ref_rows[0][0]) if (ref_rows and ref_rows[0][0]) else f"meta:obj:{obj_id}"

        meta_obj_update_encrypted(
            conn,
            session_token,
            obj_id,
            merged_doc,
            key_provider=resolved_provider,
            subject_ref=subject_ref,
            provider_ref=provider_ref,
            env=env,
        )
        migrated_meta_obj_ids.append(obj_id)

    dup_runs_consolidated = _consolidate_duplicate_sample_name_class(
        conn, SEQUENCING_RUN_CLASS_NAME
    )
    dup_aligns_consolidated = _consolidate_duplicate_sample_name_class(
        conn, ALIGNMENT_RESULT_CLASS_NAME
    )

    rem_sample_rows = _query_rows(
        conn,
        'SELECT count(*) FROM portal."Samples" '
        'WHERE "SampleName" IS NOT NULL OR "Age" IS NOT NULL '
        '   OR "Height" IS NOT NULL OR "Weight" IS NOT NULL OR "Extras" IS NOT NULL',
    )
    samples_after = int(rem_sample_rows[0][0]) if rem_sample_rows else 0
    live_meta_after, history_meta_after = _find_unencrypted_sample_meta_rows(conn, session_token)
    record_history_after = _count_record_history_sample_plaintext(conn)
    dup_runs_after = len(_find_duplicate_sample_name_objects(conn, SEQUENCING_RUN_CLASS_NAME))
    dup_aligns_after = len(_find_duplicate_sample_name_objects(conn, ALIGNMENT_RESULT_CLASS_NAME))
    ledger_failures = _count_ledger_verify_failures(conn)

    if samples_after != 0:
        raise RuntimeError(
            f"sample migration post-check failed: {samples_after} portal.Samples row(s) still contain plaintext"
        )
    if len(live_meta_after) != 0:
        raise RuntimeError(
            f"sample migration post-check failed: {len(live_meta_after)} live Meta.ObjValues row(s) remain unencrypted"
        )

    return SampleRestrictedMigrationReport(
        timestamp_utc=datetime.now(timezone.utc).isoformat(),
        mode="apply",
        samples_with_plaintext_before=samples_before,
        live_meta_unencrypted_before=live_meta_count_before,
        duplicate_run_sample_name_before=len(dup_runs_before),
        duplicate_alignment_sample_name_before=len(dup_aligns_before),
        samples_migrated=len(migrated_sample_ids),
        live_meta_rows_migrated=len(migrated_meta_obj_ids),
        duplicate_runs_consolidated=dup_runs_consolidated,
        duplicate_alignments_consolidated=dup_aligns_consolidated,
        samples_with_plaintext_after=samples_after,
        live_meta_unencrypted_after=len(live_meta_after),
        duplicate_run_sample_name_after=dup_runs_after,
        duplicate_alignment_sample_name_after=dup_aligns_after,
        remaining_meta_history_plaintext_rows=history_meta_after,
        remaining_record_history_plaintext_rows=record_history_after,
        ledger_verify_failures=ledger_failures,
        migrated_sample_ids=migrated_sample_ids,
        migrated_meta_obj_ids=migrated_meta_obj_ids,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Idempotently migrate plaintext portal.Samples restricted fields (SampleName, "
            "Age, Height, Weight, Extras) and live Meta.ObjValues rows to GoliathApp G1 "
            "AES-256-GCM envelopes, and consolidate deprecated duplicate sample_name on "
            "omics/SequencingRun and omics/AlignmentResult. Dry-run by default."
        )
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Encrypt plaintext values, NULL legacy portal.Samples columns, and consolidate duplicates.",
    )
    parser.add_argument(
        "--session-token-file",
        default="",
        help="Path to a file containing an active portal security-admin session token.",
    )
    parser.add_argument(
        "--provider-ref",
        default=None,
        help="Optional explicit provider_ref override recorded on portal.data_key rows.",
    )
    parser.add_argument(
        "--require-key-provider",
        action="store_true",
        help="Verify KeyProvider initialization even during dry-run.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    env = dict(os.environ)
    session_token = _read_session_token(args, env)
    conn_kwargs = _build_conn_kwargs(env)

    with psycopg.connect(**conn_kwargs) as conn:
        try:
            report = migrate_sample_restricted_fields(
                conn,
                session_token,
                apply=bool(args.apply),
                provider_ref=args.provider_ref,
                env=env,
                require_key_provider_on_dry_run=bool(args.require_key_provider),
            )
            if args.apply:
                conn.commit()
            else:
                conn.rollback()
        except Exception:
            conn.rollback()
            raise

    print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
