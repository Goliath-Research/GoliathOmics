"""Idempotent migration converting plaintext Patient restricted fields to GoliathApp G1 ciphertext.

This migration converts:
1. Any non-null ``portal."Patients"."ExternalID"`` or ``"YearBorn"`` plaintext values into
   ``$goliath_enc=v1`` AES-256-GCM envelopes on the patient's ``omics/Patient`` Meta object
   (via ``goliath_app.security.meta_fields.meta_obj_update_encrypted`` with
   ``subject_ref = Patients.Name``) and then sets those legacy SQL columns to ``NULL``.
2. Any live ``"Meta"."ObjValues"`` rows for ``omics/Patient`` in the active scope that still
   hold legacy unencrypted restricted field values.

History tables (``"Meta"."ObjValuesHistory"`` and ``omics_clinical.record_history``) are
intentionally NOT deleted or scrubbed by this migration; their remaining plaintext row
counts are reported so a separate approved PR can handle history scrub/purge.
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
from goliath_app.security.meta_fields import meta_obj_update_encrypted
from goliath_app.security.providers import key_provider_from_env
import psycopg

from .restricted_writes import (
    PATIENT_CLASS_NAME,
    assert_key_provider_allowed_for_env,
    ensure_patient_meta_object_scoped,
)

_VERIFIED_SSLMODES = frozenset({"verify-full", "verify-ca"})
_DEFAULT_CA_BUNDLE = "/etc/ssl/certs/ca-certificates.crt"


@dataclass(frozen=True)
class PatientRestrictedMigrationReport:
    timestamp_utc: str
    mode: str
    patients_with_plaintext_before: int
    live_meta_unencrypted_before: int
    patients_migrated: int
    live_meta_rows_migrated: int
    patients_with_plaintext_after: int
    live_meta_unencrypted_after: int
    remaining_meta_history_plaintext_rows: int
    remaining_record_history_plaintext_rows: int
    ledger_verify_failures: int
    migrated_patient_ids: list[int]
    migrated_meta_obj_ids: list[int]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _query_rows(conn: Any, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
    with conn.cursor() as cur:
        cur.execute(sql, tuple(params))
        rows = cur.fetchall() if cur.description else []
    return [tuple(r.values()) if isinstance(r, dict) else tuple(r) for r in rows]


def _parse_document(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    return {}


def _resolve_active_scope_id(conn: Any, session_token: str) -> int:
    rows = _query_rows(
        conn,
        "SELECT session_id, active_scope_id, revoked FROM portal.fn_session_resolve(%s) LIMIT 1",
        (session_token,),
    )
    if not rows:
        raise PermissionError("invalid or expired portal session token")
    session_id, active_scope_id, revoked = rows[0]
    if session_id is None or bool(revoked):
        raise PermissionError("portal session denied or revoked")
    if active_scope_id is None:
        raise PermissionError("portal session requires an active scope")
    return int(active_scope_id)


def _find_unencrypted_meta_rows(
    conn: Any,
    session_token: str,
) -> tuple[list[int], int]:
    """Return ``(live_obj_ids, history_row_count)`` from GoliathApp's G1 audit helper."""
    rows = _query_rows(
        conn,
        "SELECT source_table, record_id, obj_id, field_name "
        "FROM portal.sp_session_find_unencrypted_restricted_rows(%s, %s)",
        (session_token, PATIENT_CLASS_NAME),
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


def _count_record_history_patient_plaintext(conn: Any) -> int:
    rows = _query_rows(
        conn,
        """
        SELECT count(*)
        FROM omics_clinical.record_history
        WHERE table_name = 'portal.Patients'
          AND (
            (before_doc IS NOT NULL AND (
              (before_doc ? 'ExternalID' AND jsonb_typeof(before_doc -> 'ExternalID') <> 'null')
              OR (before_doc ? 'YearBorn' AND jsonb_typeof(before_doc -> 'YearBorn') <> 'null')
            ))
            OR
            (after_doc IS NOT NULL AND (
              (after_doc ? 'ExternalID' AND jsonb_typeof(after_doc -> 'ExternalID') <> 'null')
              OR (after_doc ? 'YearBorn' AND jsonb_typeof(after_doc -> 'YearBorn') <> 'null')
            ))
          )
        """,
    )
    return int(rows[0][0]) if rows else 0


def _count_ledger_verify_failures(conn: Any) -> int:
    rows = _query_rows(conn, "SELECT count(*) FROM portal.fn_ledger_verify_all()")
    return int(rows[0][0]) if rows else 0


def migrate_patient_restricted_fields(
    conn: Any,
    session_token: str,
    *,
    apply: bool = False,
    key_provider: Optional[KeyProvider] = None,
    provider_ref: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    require_key_provider_on_dry_run: bool = False,
) -> PatientRestrictedMigrationReport:
    """Inspect or apply idempotent G1 encryption migration for ``portal."Patients"``.

    * Fails closed if plaintext rows exist and no valid ``KeyProvider`` / KEK is
      configured (or if ``LocalKeyProvider`` is attempted in production).
    * Runs all writes inside a single DB transaction (caller owns commit/rollback
      if ``conn.autocommit`` is False; in ``--apply`` CLI mode commits only after
      all verification invariants pass).
    * Never deletes or scrubs ``"Meta"."ObjValuesHistory"`` or
      ``omics_clinical.record_history``.
    """
    active_scope_id = _resolve_active_scope_id(conn, session_token)

    patient_rows = _query_rows(
        conn,
        """
        SELECT "ID", "Name", "MetaObjectID", "ExternalID", "YearBorn"
        FROM portal."Patients"
        WHERE "ExternalID" IS NOT NULL OR "YearBorn" IS NOT NULL
        ORDER BY "ID"
        """,
    )
    live_meta_before, history_meta_count = _find_unencrypted_meta_rows(conn, session_token)
    record_history_count = _count_record_history_patient_plaintext(conn)

    patients_before = len(patient_rows)
    live_meta_count_before = len(live_meta_before)
    has_work = patients_before > 0 or live_meta_count_before > 0

    resolved_provider: Optional[KeyProvider] = key_provider
    if (apply and has_work) or require_key_provider_on_dry_run:
        if resolved_provider is None:
            resolved_provider = key_provider_from_env(env)
        if resolved_provider is None:
            raise KeyProviderSecurityError(
                "no KeyProvider available; refusing to migrate patient restricted fields"
            )
    if resolved_provider is not None:
        assert_key_provider_allowed_for_env(resolved_provider, env)

    if not apply:
        ledger_failures = _count_ledger_verify_failures(conn)
        return PatientRestrictedMigrationReport(
            timestamp_utc=datetime.now(timezone.utc).isoformat(),
            mode="dry-run",
            patients_with_plaintext_before=patients_before,
            live_meta_unencrypted_before=live_meta_count_before,
            patients_migrated=0,
            live_meta_rows_migrated=0,
            patients_with_plaintext_after=patients_before,
            live_meta_unencrypted_after=live_meta_count_before,
            remaining_meta_history_plaintext_rows=history_meta_count,
            remaining_record_history_plaintext_rows=record_history_count,
            ledger_verify_failures=ledger_failures,
            migrated_patient_ids=[],
            migrated_meta_obj_ids=[],
        )

    migrated_patient_ids: list[int] = []
    migrated_meta_obj_ids: list[int] = []
    handled_obj_ids: set[int] = set()

    for pat_id_raw, pat_name_raw, _meta_obj_raw, ext_id_raw, year_born_raw in patient_rows:
        pat_id = int(pat_id_raw)
        patient_code, meta_obj_id, _ = ensure_patient_meta_object_scoped(
            conn, pat_id, active_scope_id
        )
        doc_rows = _query_rows(
            conn,
            "SELECT document FROM portal.sp_session_meta_obj_get(%s, %s)",
            (session_token, meta_obj_id),
        )
        if not doc_rows:
            raise LookupError(f"meta object {meta_obj_id} for patient {pat_id} not found")
        merged_doc = _parse_document(doc_rows[0][0])

        if ext_id_raw is not None and not is_encrypted_envelope(merged_doc.get("external_id")):
            merged_doc["external_id"] = str(ext_id_raw)
        if year_born_raw is not None and not is_encrypted_envelope(merged_doc.get("year_born")):
            merged_doc["year_born"] = int(year_born_raw)

        meta_obj_update_encrypted(
            conn,
            session_token,
            meta_obj_id,
            merged_doc,
            key_provider=resolved_provider,
            subject_ref=patient_code or str(pat_name_raw),
            provider_ref=provider_ref,
            env=env,
        )
        _query_rows(
            conn,
            'UPDATE portal."Patients" SET "ExternalID" = NULL, "YearBorn" = NULL WHERE "ID" = %s',
            (pat_id,),
        )
        migrated_patient_ids.append(pat_id)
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
        pat_ref_rows = _query_rows(
            conn,
            'SELECT "Name" FROM portal."Patients" WHERE "MetaObjectID" = %s LIMIT 1',
            (obj_id,),
        )
        if pat_ref_rows and pat_ref_rows[0][0]:
            subject_ref = str(pat_ref_rows[0][0])
        elif isinstance(merged_doc.get("name"), str) and str(merged_doc["name"]).strip():
            subject_ref = str(merged_doc["name"]).strip()
        else:
            subject_ref = f"meta:obj:{obj_id}"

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

    remaining_patients_rows = _query_rows(
        conn,
        'SELECT count(*) FROM portal."Patients" WHERE "ExternalID" IS NOT NULL OR "YearBorn" IS NOT NULL',
    )
    patients_after = int(remaining_patients_rows[0][0]) if remaining_patients_rows else 0
    live_meta_after, history_meta_after = _find_unencrypted_meta_rows(conn, session_token)
    record_history_after = _count_record_history_patient_plaintext(conn)
    ledger_failures = _count_ledger_verify_failures(conn)

    if patients_after != 0:
        raise RuntimeError(
            f"migration post-check failed: {patients_after} portal.Patients row(s) still contain plaintext"
        )
    if len(live_meta_after) != 0:
        raise RuntimeError(
            f"migration post-check failed: {len(live_meta_after)} live Meta.ObjValues row(s) remain unencrypted"
        )

    return PatientRestrictedMigrationReport(
        timestamp_utc=datetime.now(timezone.utc).isoformat(),
        mode="apply",
        patients_with_plaintext_before=patients_before,
        live_meta_unencrypted_before=live_meta_count_before,
        patients_migrated=len(migrated_patient_ids),
        live_meta_rows_migrated=len(migrated_meta_obj_ids),
        patients_with_plaintext_after=patients_after,
        live_meta_unencrypted_after=len(live_meta_after),
        remaining_meta_history_plaintext_rows=history_meta_after,
        remaining_record_history_plaintext_rows=record_history_after,
        ledger_verify_failures=ledger_failures,
        migrated_patient_ids=migrated_patient_ids,
        migrated_meta_obj_ids=migrated_meta_obj_ids,
    )


def _build_conn_kwargs(env: Mapping[str, str]) -> dict[str, Any]:
    host = (env.get("PGHOST") or "").strip()
    dbname = (env.get("PGDATABASE") or "").strip()
    user = (env.get("PGUSER") or "").strip()
    password = env.get("PGPASSWORD") or ""
    port = int((env.get("PGPORT") or "5432").strip())
    sslmode = (env.get("PGSSLMODE") or "verify-full").strip().lower() or "verify-full"

    if not host or not dbname or not user:
        raise RuntimeError("PGHOST, PGDATABASE, and PGUSER must be set")

    if sslmode not in _VERIFIED_SSLMODES:
        raise RuntimeError(
            f"Refusing weak or unsupported PGSSLMODE={sslmode!r}; must be 'verify-full' or 'verify-ca'"
        )

    kwargs: dict[str, Any] = {
        "host": host,
        "port": port,
        "dbname": dbname,
        "user": user,
        "password": password,
        "sslmode": sslmode,
    }
    sslrootcert = (env.get("PGSSLROOTCERT") or "").strip()
    if sslrootcert:
        kwargs["sslrootcert"] = sslrootcert
    elif os.path.isfile(_DEFAULT_CA_BUNDLE):
        kwargs["sslrootcert"] = _DEFAULT_CA_BUNDLE
    return kwargs


def _read_session_token(args: argparse.Namespace, env: Mapping[str, str]) -> str:
    if args.session_token_file:
        with open(args.session_token_file, "r", encoding="utf-8") as fh:
            token = fh.read().strip()
        if token:
            return token
    token = (env.get("GOLIATH_SESSION_TOKEN") or "").strip()
    if token:
        return token
    raise RuntimeError(
        "portal security-admin session token required via --session-token-file or GOLIATH_SESSION_TOKEN"
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Idempotently migrate plaintext portal.Patients restricted fields (ExternalID, "
            "YearBorn) and legacy unencrypted live Meta.ObjValues rows to GoliathApp G1 "
            "AES-256-GCM envelopes. Dry-run by default; pass --apply to commit."
        )
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Encrypt plaintext values and NULL legacy portal.Patients columns (default: dry-run).",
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
            report = migrate_patient_restricted_fields(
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
