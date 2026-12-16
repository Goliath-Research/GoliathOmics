"""Meta registration and authorized read helpers for encrypted raw read objects (omics/StoredObject).

Records client-side envelope encryption provenance (``data_key_id``, ``plaintext_sha256``,
``ciphertext_sha256``, ``object_key``, ``subject_code``, ``file_kind``) into the existing
``omics/StoredObject`` Meta class (``AuditReads = true``) without introducing any new
``platform/*`` classes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional


@dataclass(frozen=True)
class StoredObjectRegistration:
    """Result returned after registering an encrypted object in ``omics/StoredObject``."""

    stored_object_id: int
    meta_obj_id: int
    object_key: str
    data_key_id: str
    plaintext_sha256: str
    ciphertext_sha256: str


def register_encrypted_stored_object_meta(
    conn: Any,
    *,
    location_id: int,
    record: Mapping[str, Any],
    actor_user_id: Optional[int] = None,
) -> StoredObjectRegistration:
    """Register an encrypted raw read object in ``omics/StoredObject`` (S4/S5).

    Fails closed if ``data_key_id`` or ``ciphertext_sha256`` is missing so plaintext
    uploads cannot masquerade as encrypted Meta records.
    """
    object_key = str(record.get("object_key") or "").strip()
    subject_code = str(record.get("subject_code") or "").strip()
    file_kind = str(record.get("file_kind") or "").strip().lower()
    plaintext_sha256 = str(record.get("plaintext_sha256") or "").strip().lower()
    ciphertext_sha256 = str(record.get("ciphertext_sha256") or "").strip().lower()
    data_key_id = str(record.get("data_key_id") or "").strip()
    size_bytes = int(record.get("size_bytes") or 0)
    locked_until_utc = record.get("locked_until_utc")
    object_lock_mode = str(record.get("object_lock_mode") or "NONE").strip().upper()

    if not data_key_id or not ciphertext_sha256:
        raise ValueError(
            "Encrypted omics/StoredObject registration requires both data_key_id and ciphertext_sha256"
        )

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT omics_clinical.sp_stored_object_register(
              %s, %s, %s, %s, %s, %s, %s, %s::uuid, %s::timestamptz, %s, %s
            )
            """,
            (
                int(location_id),
                object_key,
                subject_code,
                file_kind,
                plaintext_sha256,
                size_bytes,
                ciphertext_sha256,
                data_key_id,
                locked_until_utc,
                object_lock_mode,
                actor_user_id,
            ),
        )
        row = cur.fetchone()
        if row is None or row[0] is None:
            raise RuntimeError("sp_stored_object_register returned no stored_object_id")
        stored_object_id = int(row[0])

        cur.execute(
            "SELECT meta_obj_id FROM omics_clinical.stored_object WHERE id = %s",
            (stored_object_id,),
        )
        meta_row = cur.fetchone()
        if meta_row is None or meta_row[0] is None:
            raise RuntimeError(f"omics_clinical.stored_object {stored_object_id} missing meta_obj_id")
        meta_obj_id = int(meta_row[0])

    return StoredObjectRegistration(
        stored_object_id=stored_object_id,
        meta_obj_id=meta_obj_id,
        object_key=object_key,
        data_key_id=data_key_id,
        plaintext_sha256=plaintext_sha256,
        ciphertext_sha256=ciphertext_sha256,
    )


def read_stored_object_meta_authorized(
    conn: Any,
    session_token: str,
    meta_obj_id: int,
) -> dict[str, Any]:
    """Read an ``omics/StoredObject`` Meta record through GoliathApp's authorized, read-audited path."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT obj_id, class_id, class_name, document "
            "FROM portal.sp_session_meta_obj_get(%s::text, %s::integer)",
            (session_token, int(meta_obj_id)),
        )
        row = cur.fetchone()
    if row is None:
        raise PermissionError(f"omics/StoredObject {meta_obj_id} not found or not authorized")
    return {
        "obj_id": int(row[0]),
        "class_id": int(row[1]),
        "class_name": str(row[2]),
        "document": dict(row[3] or {}),
    }


__all__ = [
    "StoredObjectRegistration",
    "read_stored_object_meta_authorized",
    "register_encrypted_stored_object_meta",
]
