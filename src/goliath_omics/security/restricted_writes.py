"""G1 restricted-field write and read helpers for ``omics/Patient`` (delegates to GoliathApp).

GoliathOmics does not implement its own cryptography: all key wrapping, AES-256-GCM
envelope encryption, DEK registration, and ``meta.restricted.read`` authorization
checks are delegated strictly to ``goliath_app.security.meta_fields`` and
``goliath_app.security.providers``.
"""

from __future__ import annotations

import json
import os
from typing import Any, Mapping, Optional, Sequence

from goliath_app.security.key_providers import KeyProvider, KeyProviderSecurityError, is_production_env
from goliath_app.security.meta_fields import (
    meta_obj_get_decrypted,
    meta_obj_update_encrypted,
)
from goliath_app.security.providers import key_provider_from_env
from methyl_domain.coded_ids import validate_external_id
from methyl_domain.storage_encryption import is_production_storage_mode

PATIENT_CLASS_NAME = "omics/Patient"
PATIENT_RESTRICTED_FIELDS: frozenset[str] = frozenset({"external_id", "year_born"})


def _merged_process_env(env: Optional[Mapping[str, str]]) -> Mapping[str, str]:
    """Overlay explicit env on the process environment for deployment-mode checks."""
    if env is None:
        return os.environ
    return {**os.environ, **dict(env)}


def assert_key_provider_allowed_for_env(
    provider: KeyProvider,
    env: Optional[Mapping[str, str]] = None,
) -> None:
    """Refuse non-production KeyProviders (``local``) when running in production or real-data mode."""
    effective_env = _merged_process_env(env)
    kind = str(getattr(provider, "provider_kind", "") or "").strip().lower()
    if (is_production_env(effective_env) or is_production_storage_mode(effective_env)) and kind == "local":
        raise KeyProviderSecurityError(
            "LocalKeyProvider is prohibited in production environments; configure OpenBao "
            "(GOLIATH_KEY_PROVIDER=openbao) or another production-approved KeyProvider"
        )


class _UnsetType:
    """Sentinel distinguishing an omitted field from an explicit ``None`` clear."""


UNSET = _UnsetType()


def _query_rows(conn: Any, sql: str, params: Sequence[Any]) -> list[tuple[Any, ...]]:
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


def _normalize_external_id(
    conn: Any,
    value: Any,
    institution_id: Optional[int],
    *,
    validate_code: bool,
) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("external_id must be a string or None")
    cleaned = value.strip()
    if not cleaned:
        return None
    if validate_code:
        purpose: Optional[str] = None
        if institution_id is not None:
            inst_rows = _query_rows(
                conn,
                "SELECT external_id_purpose FROM omics_clinical.institution_code_policy WHERE institution_id = %s",
                (institution_id,),
            )
            if inst_rows and inst_rows[0][0] is not None:
                purpose = str(inst_rows[0][0])
        validate_external_id(cleaned, purpose=purpose)
    return cleaned


def _normalize_year_born(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("year_born must be an integer or None")
    if value < 1850 or value > 2100:
        raise ValueError("year_born must be between 1850 and 2100")
    return value


def ensure_patient_meta_object_scoped(
    conn: Any,
    patient_id: int,
    active_scope_id: int,
) -> tuple[str, int, Optional[int]]:
    """Return ``(patient_code, meta_obj_id, institution_id)``, mirroring if needed.

    If ``portal."Patients"."MetaObjectID"`` is not yet bound in
    ``portal."ScopedMetaObjects"``, binds it to ``active_scope_id`` using
    ``ON CONFLICT ("ObjID") DO NOTHING`` so existing scope bindings are never overwritten.
    """
    rows = _query_rows(
        conn,
        'SELECT "Name", "MetaObjectID", "InstitutionID" FROM portal."Patients" WHERE "ID" = %s',
        (patient_id,),
    )
    if not rows:
        raise LookupError(f"patient {patient_id} not found")
    patient_code = str(rows[0][0])
    meta_obj_id = int(rows[0][1]) if rows[0][1] is not None else None
    institution_id = int(rows[0][2]) if rows[0][2] is not None else None

    if meta_obj_id is None:
        mirrored = _query_rows(
            conn,
            "SELECT omics_clinical.sp_meta_mirror_patient(%s)",
            (patient_id,),
        )
        if not mirrored or mirrored[0][0] is None:
            raise RuntimeError(f"sp_meta_mirror_patient failed for patient {patient_id}")
        meta_obj_id = int(mirrored[0][0])

    _query_rows(
        conn,
        'INSERT INTO portal."ScopedMetaObjects" ("ObjID", "ScopeID") '
        'VALUES (%s, %s) ON CONFLICT ("ObjID") DO NOTHING',
        (meta_obj_id, active_scope_id),
    )
    return patient_code, meta_obj_id, institution_id


def write_patient_restricted_fields(
    conn: Any,
    session_token: str,
    patient_id: int,
    *,
    external_id: Any = UNSET,
    year_born: Any = UNSET,
    key_provider: Optional[KeyProvider] = None,
    provider_ref: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    validate_external_id_code: bool = True,
) -> int:
    """Write ``external_id`` and/or ``year_born`` encrypted via GoliathApp's G1 path.

    * Fails closed (raises ``KeyProviderSecurityError``) before mutating any rows
      when a non-null restricted value is supplied and no valid key provider / KEK
      is available.
    * Preserves all non-restricted fields and any untouched encrypted envelope on
      the existing ``omics/Patient`` Meta object (because ``Meta.sp_obj_update``
      replaces the ``Data`` JSONB wholesale).
    * Passes ``subject_ref=patient_code`` so O19 ``sp_erasure_request_execute`` /
      ``portal.sp_session_shred_subject`` destroys the subject's restricted-field
      DEKs on erasure.
    * Never writes plaintext into ``portal."Patients"."ExternalID"`` or ``"YearBorn"``.
    """
    if external_id is UNSET and year_born is UNSET:
        raise ValueError("at least one of external_id or year_born must be provided")

    active_scope_id = _resolve_active_scope_id(conn, session_token)

    rows = _query_rows(
        conn,
        'SELECT "Name", "MetaObjectID", "InstitutionID" FROM portal."Patients" WHERE "ID" = %s',
        (patient_id,),
    )
    if not rows:
        raise LookupError(f"patient {patient_id} not found")
    institution_id = int(rows[0][2]) if rows[0][2] is not None else None

    clean_ext: Optional[str] | _UnsetType = (
        UNSET
        if external_id is UNSET
        else _normalize_external_id(
            conn,
            external_id,
            institution_id,
            validate_code=validate_external_id_code,
        )
    )
    clean_year: Optional[int] | _UnsetType = (
        UNSET if year_born is UNSET else _normalize_year_born(year_born)
    )

    needs_encryption = (clean_ext is not UNSET and clean_ext is not None) or (
        clean_year is not UNSET and clean_year is not None
    )
    resolved_provider: Optional[KeyProvider] = key_provider
    if needs_encryption:
        if resolved_provider is None:
            resolved_provider = key_provider_from_env(env)
            if resolved_provider is None:
                raise KeyProviderSecurityError("no KeyProvider available for restricted field encryption")
        assert_key_provider_allowed_for_env(resolved_provider, env)
    elif resolved_provider is not None:
        assert_key_provider_allowed_for_env(resolved_provider, env)

    patient_code, meta_obj_id, _ = ensure_patient_meta_object_scoped(
        conn, patient_id, active_scope_id
    )

    existing_rows = _query_rows(
        conn,
        "SELECT document FROM portal.sp_session_meta_obj_get(%s, %s)",
        (session_token, meta_obj_id),
    )
    if not existing_rows:
        raise LookupError(f"meta object {meta_obj_id} for patient {patient_id} not found")
    merged_doc = _parse_document(existing_rows[0][0])

    if clean_ext is not UNSET:
        merged_doc["external_id"] = clean_ext
    if clean_year is not UNSET:
        merged_doc["year_born"] = clean_year

    meta_obj_update_encrypted(
        conn,
        session_token,
        meta_obj_id,
        merged_doc,
        key_provider=resolved_provider,
        subject_ref=patient_code,
        provider_ref=provider_ref,
        env=env,
    )
    return meta_obj_id


def read_patient_meta_decrypted(
    conn: Any,
    session_token: str,
    patient_id: int,
    *,
    key_provider: Optional[KeyProvider] = None,
    env: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    """Read a patient's ``omics/Patient`` Meta object through GoliathApp's G1 decrypt path.

    Sessions without ``meta.restricted.read`` receive ``[REDACTED]`` for restricted
    fields without touching key material; authorized sessions receive plaintext;
    shredded subjects receive ``[SHREDDED]``.
    """
    if key_provider is not None:
        assert_key_provider_allowed_for_env(key_provider, env)
    rows = _query_rows(
        conn,
        'SELECT "MetaObjectID" FROM portal."Patients" WHERE "ID" = %s',
        (patient_id,),
    )
    if not rows:
        raise LookupError(f"patient {patient_id} not found")
    if rows[0][0] is None:
        raise LookupError(f"patient {patient_id} has no mirrored MetaObjectID")
    meta_obj_id = int(rows[0][0])
    result: dict[str, Any] = dict(
        meta_obj_get_decrypted(
            conn,
            session_token,
            meta_obj_id,
            key_provider=key_provider,
            env=env,
        )
    )
    return result
