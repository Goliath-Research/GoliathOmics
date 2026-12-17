"""Idempotent history scrubber for legacy plaintext Patient restricted fields.

After PR-A (``scripts/migrate_patient_restricted_fields.py --apply``) encrypts all live
``portal."Patients"`` and ``"Meta"."ObjValues"`` restricted values (``external_id``,
``year_born``) via GoliathApp G1, historical copies may still exist in:

1. ``"Meta"."ObjValuesHistory"`` (``"DataBefore"`` / ``"DataAfter"`` for ``omics/Patient``)
2. ``omics_clinical.record_history`` (``before_doc`` / ``after_doc`` for ``portal.Patients``)

This module inspects (dry-run by default) or redacts (``--apply``) those legacy plaintext
values in place without deleting any history rows:

* Each plaintext value is replaced with the corresponding ``$goliath_enc=v1`` AES-256-GCM
  envelope from the current live ``omics/Patient`` Meta object when available, otherwise
  with the fixed redaction marker ``[REDACTED]``.
* Each history table is scrubbed and its H1 ledger hash chain recomputed and verified in a
  single transaction per table.
* ``--apply`` fails closed unless zero live plaintext remains in both ``portal."Patients"``
  and live ``"Meta"."ObjValues"``.
* On ``--apply``, a tamper-evident scrub audit entry is appended to
  ``portal.security_admin_audit`` recording who, when (UTC), and per-table counts without
  logging any field values.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
import sys
from typing import Any, Callable, Mapping, Optional, Sequence, TypeVar

from goliath_app.security.envelope import REDACTED_PLACEHOLDER, is_encrypted_envelope
import psycopg

from .migration import _build_conn_kwargs, _read_session_token
from .restricted_writes import PATIENT_CLASS_NAME

REDACTED_HISTORY_MARKER = REDACTED_PLACEHOLDER
SCRUB_AUDIT_ACTION_CODE = "omics.patient_restricted_history_scrub"

META_HISTORY_TABLE = '"Meta"."ObjValuesHistory"'
META_HISTORY_LEDGER = "meta.obj_values_history"
META_HISTORY_FIELDS: tuple[str, ...] = ("external_id", "year_born")

RECORD_HISTORY_TABLE = "omics_clinical.record_history"
RECORD_HISTORY_LEDGER = "omics_clinical.record_history"
RECORD_HISTORY_FIELDS: tuple[str, ...] = ("ExternalID", "YearBorn")
RECORD_HISTORY_TO_META_FIELD: Mapping[str, str] = {
    "ExternalID": "external_id",
    "YearBorn": "year_born",
}

_T = TypeVar("_T")


@dataclass(frozen=True)
class HistoryTableScrubSummary:
    table: str
    rows_with_plaintext_before: int
    fields_with_plaintext_before: int
    rows_scrubbed: int
    fields_replaced_with_envelope: int
    fields_replaced_with_redacted_marker: int
    rows_with_plaintext_after: int
    ledger_verify_failures: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PatientRestrictedHistoryScrubReport:
    timestamp_utc: str
    mode: str
    actor_user_id: int
    actor_session_id: int
    active_scope_id: Optional[int]
    db_role: str
    live_patients_plaintext: int
    live_meta_plaintext: int
    tables: list[HistoryTableScrubSummary]
    audit_id: Optional[int]
    ledger_verify_failures_all: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp_utc": self.timestamp_utc,
            "mode": self.mode,
            "actor_user_id": self.actor_user_id,
            "actor_session_id": self.actor_session_id,
            "active_scope_id": self.active_scope_id,
            "db_role": self.db_role,
            "live_patients_plaintext": self.live_patients_plaintext,
            "live_meta_plaintext": self.live_meta_plaintext,
            "tables": [t.to_dict() for t in self.tables],
            "audit_id": self.audit_id,
            "ledger_verify_failures_all": self.ledger_verify_failures_all,
        }


def _query_rows(conn: Any, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
    with conn.cursor() as cur:
        cur.execute(sql, tuple(params))
        rows = cur.fetchall() if cur.description else []
    return [tuple(r.values()) if isinstance(r, dict) else tuple(r) for r in rows]


def _execute(conn: Any, sql: str, params: Sequence[Any] = ()) -> None:
    with conn.cursor() as cur:
        cur.execute(sql, tuple(params))


def _parse_json_doc(raw: Any) -> Optional[dict[str, Any]]:
    if raw is None:
        return None
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    return None


def _is_plaintext_restricted_value(value: Any) -> bool:
    if value is None:
        return False
    if value == REDACTED_HISTORY_MARKER:
        return False
    if is_encrypted_envelope(value):
        return False
    return True


def _resolve_security_admin_session(
    conn: Any,
    session_token: str,
) -> tuple[int, int, Optional[int], str]:
    rows = _query_rows(
        conn,
        "SELECT session_id, user_id, active_scope_id "
        "FROM portal.fn_session_security_admin_require(%s, NULL) LIMIT 1",
        (session_token,),
    )
    if not rows:
        raise PermissionError("security-admin portal session required")
    session_id, user_id, active_scope_id = rows[0]
    role_rows = _query_rows(conn, "SELECT current_user::text")
    db_role = str(role_rows[0][0]) if role_rows else ""
    return (
        int(session_id),
        int(user_id),
        int(active_scope_id) if active_scope_id is not None else None,
        db_role,
    )


def _resolve_patient_class_id(conn: Any) -> int:
    rows = _query_rows(
        conn,
        'SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = %s LIMIT 1',
        (PATIENT_CLASS_NAME,),
    )
    if not rows:
        raise LookupError(f"Meta class {PATIENT_CLASS_NAME!r} not found")
    return int(rows[0][0])


def _count_live_plaintext(conn: Any, patient_class_id: int) -> tuple[int, int]:
    pat_rows = _query_rows(
        conn,
        'SELECT count(*) FROM portal."Patients" '
        'WHERE "ExternalID" IS NOT NULL OR "YearBorn" IS NOT NULL',
    )
    patients_live = int(pat_rows[0][0]) if pat_rows else 0

    meta_rows = _query_rows(
        conn,
        """
        SELECT "Data"
        FROM "Meta"."ObjValues"
        WHERE "ClassID" = %s
          AND (
            ("Data" ? 'external_id' AND jsonb_typeof("Data" -> 'external_id') <> 'null')
            OR ("Data" ? 'year_born' AND jsonb_typeof("Data" -> 'year_born') <> 'null')
          )
        """,
        (patient_class_id,),
    )
    meta_live = 0
    for (raw_doc,) in meta_rows:
        doc = _parse_json_doc(raw_doc) or {}
        if any(_is_plaintext_restricted_value(doc.get(f)) for f in META_HISTORY_FIELDS):
            meta_live += 1
    return patients_live, meta_live


def _is_ledger_registered(conn: Any, ledger_name: str) -> bool:
    rows = _query_rows(
        conn,
        "SELECT EXISTS (SELECT 1 FROM portal.ledger_registry WHERE ledger_name = %s)",
        (ledger_name,),
    )
    return bool(rows and rows[0][0])


def _trigger_exists(conn: Any, table_regclass: str, trigger_name: str) -> bool:
    rows = _query_rows(
        conn,
        "SELECT EXISTS ("
        "  SELECT 1 FROM pg_trigger "
        "  WHERE tgrelid = %s::regclass AND tgname = %s AND NOT tgisinternal"
        ")",
        (table_regclass, trigger_name),
    )
    return bool(rows and rows[0][0])


def _count_ledger_verify(conn: Any, ledger_name: str) -> int:
    if not _is_ledger_registered(conn, ledger_name):
        return 0
    rows = _query_rows(
        conn,
        "SELECT count(*) FROM portal.fn_ledger_verify(%s)",
        (ledger_name,),
    )
    return int(rows[0][0]) if rows else 0


def _count_ledger_verify_all(conn: Any) -> int:
    rows = _query_rows(conn, "SELECT count(*) FROM portal.fn_ledger_verify_all()")
    return int(rows[0][0]) if rows else 0


def _rechain_ledger(
    conn: Any,
    *,
    ledger_name: str,
    table_sql: str,
    start_seq: int,
) -> None:
    """Recompute ``prev_hash``, ``row_hash``, and ``portal.ledger_head.last_hash`` from ``start_seq``."""
    _execute(conn, "SET LOCAL \"TimeZone\" = 'UTC'")
    _execute(conn, "SET LOCAL bytea_output = 'hex'")
    _execute(conn, "SET LOCAL extra_float_digits = '1'")

    prev_hash: Optional[bytes] = None
    if start_seq > 1:
        prev_rows = _query_rows(
            conn,
            f"""
            SELECT x.row_hash
            FROM (
              SELECT t.ledger_seq AS seq, t.row_hash FROM {table_sql} t WHERE t.ledger_seq = %s
              UNION ALL
              SELECT s.ledger_seq AS seq, s.row_hash
              FROM portal.ledger_tombstone s
              WHERE s.ledger_name = %s AND s.ledger_seq = %s
            ) x
            LIMIT 1
            """,
            (start_seq - 1, ledger_name, start_seq - 1),
        )
        if not prev_rows:
            raise RuntimeError(
                f"ledger {ledger_name} missing predecessor sequence {start_seq - 1} during re-chain"
            )
        prev_hash = bytes(prev_rows[0][0]) if prev_rows[0][0] is not None else None

    entries = _query_rows(
        conn,
        f"""
        SELECT x.seq, x.row_ctid, x.row_hash
        FROM (
          SELECT t.ledger_seq AS seq, t.ctid AS row_ctid, t.row_hash
          FROM {table_sql} t
          WHERE t.ledger_seq >= %s
          UNION ALL
          SELECT s.ledger_seq AS seq, NULL::tid AS row_ctid, s.row_hash
          FROM portal.ledger_tombstone s
          WHERE s.ledger_name = %s AND s.ledger_seq >= %s
        ) x
        ORDER BY x.seq
        """,
        (start_seq, ledger_name, start_seq),
    )

    for _seq, row_ctid, existing_hash in entries:
        if row_ctid is None:
            prev_hash = bytes(existing_hash) if existing_hash is not None else None
            continue
        updated = _query_rows(
            conn,
            f"UPDATE {table_sql} AS t "
            "SET prev_hash = %s, row_hash = NULL "
            "WHERE t.ctid = %s "
            "RETURNING t.ctid, portal.fn_ledger_row_hash(%s, to_jsonb(t.*))",
            (prev_hash, row_ctid, prev_hash),
        )
        if not updated:
            raise RuntimeError(f"failed to update ledger row during re-chain of {ledger_name}")
        new_ctid, new_hash = updated[0]
        new_hash_bytes = bytes(new_hash)
        _execute(
            conn,
            f"UPDATE {table_sql} AS t SET row_hash = %s WHERE t.ctid = %s",
            (new_hash_bytes, new_ctid),
        )
        prev_hash = new_hash_bytes

    _execute(
        conn,
        "UPDATE portal.ledger_head "
        "SET last_hash = %s, updated_at_utc = now() "
        "WHERE ledger_name = %s",
        (prev_hash, ledger_name),
    )


def _run_in_table_transaction(conn: Any, fn: Callable[[], _T]) -> _T:
    if getattr(conn, "autocommit", False):
        with conn.transaction():
            return fn()
    try:
        result = fn()
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise


def _scrub_doc_fields(
    doc: Optional[dict[str, Any]],
    *,
    field_to_meta_key: Mapping[str, str],
    live_envelopes: Mapping[str, dict[str, Any]],
) -> tuple[Optional[dict[str, Any]], int, int, int]:
    """Return ``(updated_doc, plaintext_count, replaced_envelope_count, replaced_marker_count)``."""
    if doc is None:
        return None, 0, 0, 0
    out = dict(doc)
    plaintext_count = 0
    envelope_count = 0
    marker_count = 0
    for doc_key, meta_key in field_to_meta_key.items():
        if doc_key not in out:
            continue
        val = out[doc_key]
        if not _is_plaintext_restricted_value(val):
            continue
        plaintext_count += 1
        live_env = live_envelopes.get(meta_key)
        if live_env is not None and is_encrypted_envelope(live_env):
            out[doc_key] = dict(live_env)
            envelope_count += 1
        else:
            out[doc_key] = REDACTED_HISTORY_MARKER
            marker_count += 1
    return out, plaintext_count, envelope_count, marker_count


def _extract_live_envelopes(raw_doc: Any) -> dict[str, dict[str, Any]]:
    doc = _parse_json_doc(raw_doc) or {}
    out: dict[str, dict[str, Any]] = {}
    for field in META_HISTORY_FIELDS:
        val = doc.get(field)
        if isinstance(val, dict) and is_encrypted_envelope(val):
            out[field] = dict(val)
    return out


def _inspect_or_scrub_meta_history(
    conn: Any,
    patient_class_id: int,
    *,
    apply: bool,
) -> HistoryTableScrubSummary:
    field_map = {f: f for f in META_HISTORY_FIELDS}
    has_ledger = _is_ledger_registered(conn, META_HISTORY_LEDGER)
    if apply and has_ledger:
        _query_rows(
            conn,
            "SELECT last_seq FROM portal.ledger_head WHERE ledger_name = %s FOR UPDATE",
            (META_HISTORY_LEDGER,),
        )

    rows = _query_rows(
        conn,
        """
        SELECT "HistoryID", "ObjID", "DataBefore", "DataAfter", ledger_seq
        FROM "Meta"."ObjValuesHistory"
        WHERE "LevelClassID" = %s
          AND ("DataBefore" IS NOT NULL OR "DataAfter" IS NOT NULL)
        ORDER BY "HistoryID"
        """,
        (patient_class_id,),
    )

    candidate_rows: list[tuple[int, int, Optional[dict[str, Any]], Optional[dict[str, Any]], Optional[int]]] = []
    obj_ids: set[int] = set()
    for hist_id_raw, obj_id_raw, before_raw, after_raw, seq_raw in rows:
        before_doc = _parse_json_doc(before_raw)
        after_doc = _parse_json_doc(after_raw)
        has_pt = any(
            (before_doc is not None and _is_plaintext_restricted_value(before_doc.get(f)))
            or (after_doc is not None and _is_plaintext_restricted_value(after_doc.get(f)))
            for f in META_HISTORY_FIELDS
        )
        if has_pt:
            obj_id = int(obj_id_raw)
            obj_ids.add(obj_id)
            candidate_rows.append(
                (
                    int(hist_id_raw),
                    obj_id,
                    before_doc,
                    after_doc,
                    int(seq_raw) if seq_raw is not None else None,
                )
            )

    live_by_obj: dict[int, dict[str, dict[str, Any]]] = {}
    if obj_ids:
        live_rows = _query_rows(
            conn,
            'SELECT "ObjID", "Data" FROM "Meta"."ObjValues" '
            'WHERE "ClassID" = %s AND "ObjID" = ANY(%s)',
            (patient_class_id, sorted(obj_ids)),
        )
        for obj_id_raw, data_raw in live_rows:
            live_by_obj[int(obj_id_raw)] = _extract_live_envelopes(data_raw)

    rows_before = len(candidate_rows)
    fields_before = 0
    replaced_env = 0
    replaced_marker = 0
    updates: list[tuple[int, Optional[dict[str, Any]], Optional[dict[str, Any]], Optional[int]]] = []

    for hist_id, obj_id, before_doc, after_doc, seq in candidate_rows:
        envelopes = live_by_obj.get(obj_id, {})
        new_before, pt_b, env_b, mrk_b = _scrub_doc_fields(
            before_doc, field_to_meta_key=field_map, live_envelopes=envelopes
        )
        new_after, pt_a, env_a, mrk_a = _scrub_doc_fields(
            after_doc, field_to_meta_key=field_map, live_envelopes=envelopes
        )
        fields_before += pt_b + pt_a
        replaced_env += env_b + env_a
        replaced_marker += mrk_b + mrk_a
        updates.append((hist_id, new_before, new_after, seq))

    if not apply:
        return HistoryTableScrubSummary(
            table=META_HISTORY_TABLE,
            rows_with_plaintext_before=rows_before,
            fields_with_plaintext_before=fields_before,
            rows_scrubbed=0,
            fields_replaced_with_envelope=replaced_env,
            fields_replaced_with_redacted_marker=replaced_marker,
            rows_with_plaintext_after=rows_before,
            ledger_verify_failures=_count_ledger_verify(conn, META_HISTORY_LEDGER),
        )

    if updates:
        has_guard = _trigger_exists(conn, META_HISTORY_TABLE, "trg_ledger_guard")
        if has_guard:
            _execute(conn, f"ALTER TABLE {META_HISTORY_TABLE} DISABLE TRIGGER trg_ledger_guard")
        try:
            min_seq: Optional[int] = None
            for hist_id, new_before, new_after, seq in updates:
                _execute(
                    conn,
                    f'UPDATE {META_HISTORY_TABLE} '
                    'SET "DataBefore" = %s::jsonb, "DataAfter" = %s::jsonb '
                    'WHERE "HistoryID" = %s',
                    (
                        json.dumps(new_before) if new_before is not None else None,
                        json.dumps(new_after) if new_after is not None else None,
                        hist_id,
                    ),
                )
                if seq is not None and (min_seq is None or seq < min_seq):
                    min_seq = seq
            if has_ledger and min_seq is not None:
                _rechain_ledger(
                    conn,
                    ledger_name=META_HISTORY_LEDGER,
                    table_sql=META_HISTORY_TABLE,
                    start_seq=min_seq,
                )
        finally:
            if has_guard:
                _execute(conn, f"ALTER TABLE {META_HISTORY_TABLE} ENABLE TRIGGER trg_ledger_guard")

    # Post-check inside the same transaction before commit.
    remaining_rows = _query_rows(
        conn,
        """
        SELECT "DataBefore", "DataAfter"
        FROM "Meta"."ObjValuesHistory"
        WHERE "LevelClassID" = %s
          AND ("DataBefore" IS NOT NULL OR "DataAfter" IS NOT NULL)
        """,
        (patient_class_id,),
    )
    rows_after = 0
    for before_raw, after_raw in remaining_rows:
        b_doc = _parse_json_doc(before_raw)
        a_doc = _parse_json_doc(after_raw)
        if any(
            (b_doc is not None and _is_plaintext_restricted_value(b_doc.get(f)))
            or (a_doc is not None and _is_plaintext_restricted_value(a_doc.get(f)))
            for f in META_HISTORY_FIELDS
        ):
            rows_after += 1

    verify_failures = _count_ledger_verify(conn, META_HISTORY_LEDGER)
    if rows_after != 0:
        raise RuntimeError(
            f"post-check failed: {rows_after} row(s) in {META_HISTORY_TABLE} still contain plaintext"
        )
    if verify_failures != 0:
        raise RuntimeError(
            f"ledger verification failed for {META_HISTORY_LEDGER}: {verify_failures} issue(s)"
        )

    return HistoryTableScrubSummary(
        table=META_HISTORY_TABLE,
        rows_with_plaintext_before=rows_before,
        fields_with_plaintext_before=fields_before,
        rows_scrubbed=len(updates),
        fields_replaced_with_envelope=replaced_env,
        fields_replaced_with_redacted_marker=replaced_marker,
        rows_with_plaintext_after=rows_after,
        ledger_verify_failures=verify_failures,
    )


def _inspect_or_scrub_record_history(
    conn: Any,
    patient_class_id: int,
    *,
    apply: bool,
) -> HistoryTableScrubSummary:
    has_ledger = _is_ledger_registered(conn, RECORD_HISTORY_LEDGER)
    if apply and has_ledger:
        _query_rows(
            conn,
            "SELECT last_seq FROM portal.ledger_head WHERE ledger_name = %s FOR UPDATE",
            (RECORD_HISTORY_LEDGER,),
        )

    rows = _query_rows(
        conn,
        """
        SELECT history_id, row_key, before_doc, after_doc, ledger_seq
        FROM omics_clinical.record_history
        WHERE table_name = 'portal.Patients'
          AND (before_doc IS NOT NULL OR after_doc IS NOT NULL)
        ORDER BY history_id
        """,
    )

    candidate_rows: list[
        tuple[int, Optional[int], Optional[dict[str, Any]], Optional[dict[str, Any]], Optional[int]]
    ] = []
    patient_ids: set[int] = set()
    for hist_id_raw, row_key_raw, before_raw, after_raw, seq_raw in rows:
        before_doc = _parse_json_doc(before_raw)
        after_doc = _parse_json_doc(after_raw)
        has_pt = any(
            (before_doc is not None and _is_plaintext_restricted_value(before_doc.get(f)))
            or (after_doc is not None and _is_plaintext_restricted_value(after_doc.get(f)))
            for f in RECORD_HISTORY_FIELDS
        )
        if not has_pt:
            continue
        rk = _parse_json_doc(row_key_raw) or {}
        pat_id_val = rk.get("ID")
        pat_id: Optional[int] = None
        if pat_id_val is not None:
            try:
                pat_id = int(pat_id_val)
                patient_ids.add(pat_id)
            except (TypeError, ValueError):
                pat_id = None
        candidate_rows.append(
            (
                int(hist_id_raw),
                pat_id,
                before_doc,
                after_doc,
                int(seq_raw) if seq_raw is not None else None,
            )
        )

    live_by_patient: dict[int, dict[str, dict[str, Any]]] = {}
    if patient_ids:
        live_rows = _query_rows(
            conn,
            """
            SELECT p."ID", v."Data"
            FROM portal."Patients" p
            JOIN "Meta"."ObjValues" v
              ON v."ObjID" = p."MetaObjectID"
             AND v."ClassID" = %s
            WHERE p."ID" = ANY(%s)
            """,
            (patient_class_id, sorted(patient_ids)),
        )
        for pat_id_raw, data_raw in live_rows:
            live_by_patient[int(pat_id_raw)] = _extract_live_envelopes(data_raw)

    rows_before = len(candidate_rows)
    fields_before = 0
    replaced_env = 0
    replaced_marker = 0
    updates: list[tuple[int, Optional[dict[str, Any]], Optional[dict[str, Any]], Optional[int]]] = []

    for hist_id, pat_id, before_doc, after_doc, seq in candidate_rows:
        envelopes = live_by_patient.get(pat_id, {}) if pat_id is not None else {}
        new_before, pt_b, env_b, mrk_b = _scrub_doc_fields(
            before_doc,
            field_to_meta_key=RECORD_HISTORY_TO_META_FIELD,
            live_envelopes=envelopes,
        )
        new_after, pt_a, env_a, mrk_a = _scrub_doc_fields(
            after_doc,
            field_to_meta_key=RECORD_HISTORY_TO_META_FIELD,
            live_envelopes=envelopes,
        )
        fields_before += pt_b + pt_a
        replaced_env += env_b + env_a
        replaced_marker += mrk_b + mrk_a
        updates.append((hist_id, new_before, new_after, seq))

    if not apply:
        return HistoryTableScrubSummary(
            table=RECORD_HISTORY_TABLE,
            rows_with_plaintext_before=rows_before,
            fields_with_plaintext_before=fields_before,
            rows_scrubbed=0,
            fields_replaced_with_envelope=replaced_env,
            fields_replaced_with_redacted_marker=replaced_marker,
            rows_with_plaintext_after=rows_before,
            ledger_verify_failures=_count_ledger_verify(conn, RECORD_HISTORY_LEDGER),
        )

    if updates:
        guards = [
            trig
            for trig in ("trg_ledger_guard", "trg_omics_record_history_guard")
            if _trigger_exists(conn, RECORD_HISTORY_TABLE, trig)
        ]
        for trig in guards:
            _execute(conn, f"ALTER TABLE {RECORD_HISTORY_TABLE} DISABLE TRIGGER {trig}")
        try:
            min_seq: Optional[int] = None
            for hist_id, new_before, new_after, seq in updates:
                _execute(
                    conn,
                    f"UPDATE {RECORD_HISTORY_TABLE} "
                    "SET before_doc = %s::jsonb, after_doc = %s::jsonb "
                    "WHERE history_id = %s",
                    (
                        json.dumps(new_before) if new_before is not None else None,
                        json.dumps(new_after) if new_after is not None else None,
                        hist_id,
                    ),
                )
                if seq is not None and (min_seq is None or seq < min_seq):
                    min_seq = seq
            if has_ledger and min_seq is not None:
                _rechain_ledger(
                    conn,
                    ledger_name=RECORD_HISTORY_LEDGER,
                    table_sql=RECORD_HISTORY_TABLE,
                    start_seq=min_seq,
                )
        finally:
            for trig in guards:
                _execute(conn, f"ALTER TABLE {RECORD_HISTORY_TABLE} ENABLE TRIGGER {trig}")

    remaining_rows = _query_rows(
        conn,
        """
        SELECT before_doc, after_doc
        FROM omics_clinical.record_history
        WHERE table_name = 'portal.Patients'
          AND (before_doc IS NOT NULL OR after_doc IS NOT NULL)
        """,
    )
    rows_after = 0
    for before_raw, after_raw in remaining_rows:
        b_doc = _parse_json_doc(before_raw)
        a_doc = _parse_json_doc(after_raw)
        if any(
            (b_doc is not None and _is_plaintext_restricted_value(b_doc.get(f)))
            or (a_doc is not None and _is_plaintext_restricted_value(a_doc.get(f)))
            for f in RECORD_HISTORY_FIELDS
        ):
            rows_after += 1

    verify_failures = _count_ledger_verify(conn, RECORD_HISTORY_LEDGER)
    if rows_after != 0:
        raise RuntimeError(
            f"post-check failed: {rows_after} row(s) in {RECORD_HISTORY_TABLE} still contain plaintext"
        )
    if verify_failures != 0:
        raise RuntimeError(
            f"ledger verification failed for {RECORD_HISTORY_LEDGER}: {verify_failures} issue(s)"
        )

    return HistoryTableScrubSummary(
        table=RECORD_HISTORY_TABLE,
        rows_with_plaintext_before=rows_before,
        fields_with_plaintext_before=fields_before,
        rows_scrubbed=len(updates),
        fields_replaced_with_envelope=replaced_env,
        fields_replaced_with_redacted_marker=replaced_marker,
        rows_with_plaintext_after=rows_after,
        ledger_verify_failures=verify_failures,
    )


def _write_scrub_audit_entry(
    conn: Any,
    *,
    session_id: int,
    actor_user_id: int,
    active_scope_id: Optional[int],
    db_role: str,
    timestamp_utc: str,
    summaries: Sequence[HistoryTableScrubSummary],
) -> int:
    payload = {
        "timestamp_utc": timestamp_utc,
        "db_role": db_role,
        "tables": [
            {
                "table": s.table,
                "rows_with_plaintext_before": s.rows_with_plaintext_before,
                "fields_with_plaintext_before": s.fields_with_plaintext_before,
                "rows_scrubbed": s.rows_scrubbed,
                "fields_replaced_with_envelope": s.fields_replaced_with_envelope,
                "fields_replaced_with_redacted_marker": s.fields_replaced_with_redacted_marker,
                "rows_with_plaintext_after": s.rows_with_plaintext_after,
            }
            for s in summaries
        ],
    }
    rows = _query_rows(
        conn,
        """
        INSERT INTO portal.security_admin_audit (
          session_id, actor_user_id, scope_id, action_code, payload
        ) VALUES (%s, %s, %s, %s, %s::jsonb)
        RETURNING audit_id
        """,
        (
            session_id,
            actor_user_id,
            active_scope_id,
            SCRUB_AUDIT_ACTION_CODE,
            json.dumps(payload, sort_keys=True),
        ),
    )
    return int(rows[0][0])


def scrub_patient_restricted_history(
    conn: Any,
    session_token: str,
    *,
    apply: bool = False,
) -> PatientRestrictedHistoryScrubReport:
    """Inspect or redact plaintext Patient restricted fields in history tables.

    * Dry-run by default (``apply=False``): reports counts per table, performs no writes.
    * ``apply=True`` fails closed unless zero plaintext remains in live
      ``portal."Patients"`` and live ``"Meta"."ObjValues"``.
    * Never deletes whole history rows; replaces plaintext values with the live
      ``$goliath_enc=v1`` envelope when available, otherwise ``[REDACTED]``.
    * Scrubs and re-chains each history table in its own single transaction.
    * Writes a scrub audit entry to ``portal.security_admin_audit`` (who/when UTC/counts,
      no field values) on ``apply=True``.
    """
    session_id, actor_user_id, active_scope_id, db_role = _resolve_security_admin_session(
        conn, session_token
    )
    patient_class_id = _resolve_patient_class_id(conn)
    live_patients_pt, live_meta_pt = _count_live_plaintext(conn, patient_class_id)
    now_utc = datetime.now(timezone.utc).isoformat()

    if not apply:
        meta_summary = _inspect_or_scrub_meta_history(conn, patient_class_id, apply=False)
        record_summary = _inspect_or_scrub_record_history(conn, patient_class_id, apply=False)
        all_failures = _count_ledger_verify_all(conn)
        if not getattr(conn, "autocommit", False):
            conn.rollback()
        return PatientRestrictedHistoryScrubReport(
            timestamp_utc=now_utc,
            mode="dry-run",
            actor_user_id=actor_user_id,
            actor_session_id=session_id,
            active_scope_id=active_scope_id,
            db_role=db_role,
            live_patients_plaintext=live_patients_pt,
            live_meta_plaintext=live_meta_pt,
            tables=[meta_summary, record_summary],
            audit_id=None,
            ledger_verify_failures_all=all_failures,
        )

    # End the read-only pre-check transaction cleanly before evaluating fail-closed gate
    # and opening one transaction per table.
    if not getattr(conn, "autocommit", False):
        conn.rollback()

    if live_patients_pt != 0 or live_meta_pt != 0:
        raise RuntimeError(
            "Refusing to scrub Patient history while live plaintext remains "
            f"(portal.Patients={live_patients_pt}, live Meta.ObjValues={live_meta_pt}); "
            "run scripts/migrate_patient_restricted_fields.py --apply first"
        )

    meta_summary = _run_in_table_transaction(
        conn,
        lambda: _inspect_or_scrub_meta_history(conn, patient_class_id, apply=True),
    )
    record_summary = _run_in_table_transaction(
        conn,
        lambda: _inspect_or_scrub_record_history(conn, patient_class_id, apply=True),
    )
    summaries = [meta_summary, record_summary]

    audit_id = _run_in_table_transaction(
        conn,
        lambda: _write_scrub_audit_entry(
            conn,
            session_id=session_id,
            actor_user_id=actor_user_id,
            active_scope_id=active_scope_id,
            db_role=db_role,
            timestamp_utc=now_utc,
            summaries=summaries,
        ),
    )

    all_failures = _count_ledger_verify_all(conn)
    if not getattr(conn, "autocommit", False):
        conn.rollback()
    if all_failures != 0:
        raise RuntimeError(
            f"global ledger verification failed after history scrub: {all_failures} issue(s)"
        )

    return PatientRestrictedHistoryScrubReport(
        timestamp_utc=now_utc,
        mode="apply",
        actor_user_id=actor_user_id,
        actor_session_id=session_id,
        active_scope_id=active_scope_id,
        db_role=db_role,
        live_patients_plaintext=live_patients_pt,
        live_meta_plaintext=live_meta_pt,
        tables=summaries,
        audit_id=audit_id,
        ledger_verify_failures_all=all_failures,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Idempotently redact legacy plaintext Patient restricted fields (external_id, "
            "year_born) in \"Meta\".\"ObjValuesHistory\" and omics_clinical.record_history "
            "without deleting rows. Dry-run by default; pass --apply to redact."
        )
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Redact plaintext history values in place (one transaction per table) and write an audit entry.",
    )
    parser.add_argument(
        "--session-token-file",
        default="",
        help="Path to a file containing an active portal security-admin session token.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    env = dict(os.environ)
    session_token = _read_session_token(args, env)
    conn_kwargs = _build_conn_kwargs(env)

    with psycopg.connect(**conn_kwargs) as conn:
        report = scrub_patient_restricted_history(
            conn,
            session_token,
            apply=bool(args.apply),
        )

    print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
