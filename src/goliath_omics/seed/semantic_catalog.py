"""Seed portal.semantic_* registry from goliath_omics.semantic.catalog."""

from __future__ import annotations

import json
import os
import sys

from goliath_app.semantic.export import _schema_id, content_hash_for, relation_payload

from goliath_omics.seed.views_dashboards import seed_views_and_dashboards
from goliath_omics.semantic.catalog import (
    SEMANTIC_CATALOG,
    SEMANTIC_RELATIONS,
    SEMANTIC_REQUESTS,
)
from goliath_omics.semantic.export import request_row_type


OMICS_NAMESPACE = "omics"
OMICS_OWNER_APP = "goliath_omics"

# HIPAA O13 / GoliathApp G4: result row key carrying the audited object id per entity.
AUDIT_OBJECT_ID_KEYS: dict[str, str] = {
    "patient": "patient_id",
    "sample": "sample_id",
}


def _connect():
    import psycopg

    return psycopg.connect(
        host=os.environ["PGHOST"],
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ["PGDATABASE"],
        user=os.environ["PGUSER"],
        password=os.environ.get("PGPASSWORD"),
    )


def _entity_by_code(code: str):
    for entity in SEMANTIC_CATALOG:
        if entity.code == code:
            return entity
    raise KeyError(f"unknown entity code {code}")


def _resolve_meta_class_id(cur, entity):
    if entity.meta_class_id is not None:
        return entity.meta_class_id
    # Meta storage class, else the owning class of an entity stored outside Meta.
    name = entity.meta_class_name or entity.owner_class_name
    if not name:
        return None
    cur.execute(
        """
        SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = %s
        """,
        (name,),
    )
    row = cur.fetchone()
    return int(row[0]) if row is not None else None


def seed(conn) -> int:
    count = 0
    entity_ids: dict[str, int] = {}
    with conn.cursor() as cur:
        # GoliathOmics owns the omics namespace (display name kept if already set).
        cur.execute(
            """
            INSERT INTO portal.semantic_namespace (code, display_name, owner_app)
            VALUES (%s, %s, %s)
            ON CONFLICT (code) DO UPDATE SET owner_app = EXCLUDED.owner_app
            """,
            (OMICS_NAMESPACE, OMICS_NAMESPACE, OMICS_OWNER_APP),
        )
        for entity in SEMANTIC_CATALOG:
            meta_class_id = _resolve_meta_class_id(cur, entity)
            row_schema = entity.row_model.model_json_schema(mode="serialization")
            entity_hash = content_hash_for(
                {
                    "namespace": entity.namespace,
                    "code": entity.code,
                    "schema_version": entity.schema_version,
                    "meta_class_id": entity.meta_class_id,
                    "meta_class_name": entity.meta_class_name,
                    **({"owner_class_name": entity.owner_class_name} if entity.owner_class_name else {}),
                    "row_schema": row_schema,
                    "attributes": [a.__dict__ for a in entity.attributes],
                }
            )
            cur.execute(
                """
                CALL portal.sp_semantic_register_entity(
                  %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                """,
                (
                    entity.namespace,
                    entity.code,
                    entity.display_name,
                    entity.description,
                    _schema_id(entity),
                    entity.schema_version,
                    entity_hash,
                    entity.storage_relation,
                    meta_class_id,
                ),
            )
            cur.execute(
                """
                SELECT id FROM portal.semantic_entity
                WHERE namespace = %s AND code = %s
                """,
                (entity.namespace, entity.code),
            )
            row = cur.fetchone()
            assert row is not None
            entity_ids[entity.code] = int(row[0])
            for attr in entity.attributes:
                cur.execute(
                    """
                    CALL portal.sp_semantic_register_attribute(
                      %s, %s, %s, %s, %s, %s, %s
                    )
                    """,
                    (
                        entity_ids[entity.code],
                        attr.code,
                        attr.column_name,
                        attr.json_type,
                        attr.role,
                        list(attr.filterable_ops),
                        attr.sensitivity,
                    ),
                )
            count += 1

        cur.execute(
            "SELECT to_regprocedure('\"Meta\".sp_semantic_sync_meta_links(text)') IS NOT NULL"
        )
        sync_row = cur.fetchone()
        if sync_row and sync_row[0]:
            cur.execute('SELECT "Meta".sp_semantic_sync_meta_links(%s)', (OMICS_NAMESPACE,))

        for rel in SEMANTIC_RELATIONS:
            src_ns, src_code = rel.source_entity.split(".", 1)
            tgt_ns, tgt_code = rel.target_entity.split(".", 1)
            cur.execute(
                "SELECT id FROM portal.semantic_entity WHERE namespace = %s AND code = %s",
                (src_ns, src_code),
            )
            src_row = cur.fetchone()
            cur.execute(
                "SELECT id FROM portal.semantic_entity WHERE namespace = %s AND code = %s",
                (tgt_ns, tgt_code),
            )
            tgt_row = cur.fetchone()
            if src_row is None or tgt_row is None:
                continue
            payload = relation_payload(rel)
            cur.execute(
                """
                CALL portal.sp_semantic_register_relation(
                  %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                """,
                (
                    rel.namespace,
                    int(src_row[0]),
                    int(tgt_row[0]),
                    rel.code,
                    rel.display_name,
                    rel.description,
                    rel.inverse_code,
                    rel.cardinality,
                    rel.min_card,
                    rel.max_card,
                    rel.is_hierarchical,
                    rel.source_attribute_code,
                    rel.target_attribute_code,
                    rel.navigation_role,
                    list(rel.allowed_transitions),
                    None,
                    payload["content_hash"],
                ),
            )
            count += 1

        for req in SEMANTIC_REQUESTS:
            entity = _entity_by_code(req.entity_code)
            params_schema = req.params_model.model_json_schema(mode="serialization")
            result_schema = req.result_row_model.model_json_schema(mode="serialization")
            filter_payload = (
                req.filter_template.model_dump(mode="json") if req.filter_template else None
            )
            req_hash = content_hash_for(
                {
                    "request_code": req.request_code,
                    "version": req.version,
                    "params_schema": params_schema,
                    "result_schema": result_schema,
                    "filter_template": filter_payload,
                }
            )
            row_type = request_row_type(req, entity)
            cur.execute(
                """
                CALL portal.sp_semantic_register_request(
                  %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s::jsonb, %s, %s, %s
                )
                """,
                (
                    req.request_code,
                    req.version,
                    req.namespace,
                    entity_ids[req.entity_code],
                    req.target_kind,
                    req.target_name,
                    row_type,
                    json.dumps(params_schema),
                    json.dumps(result_schema),
                    req_hash,
                    json.dumps(filter_payload) if filter_payload is not None else None,
                    req.required_permission,
                    req.max_rows,
                    req.base_namespace,
                ),
            )
            count += 1
        ensure_request_permissions(cur)
        grant_entity_class_read(cur)
        sync_semantic_nav_and_action_bindings(cur, entity_ids)
        # O13 / G4: bind audit_object_id_key so portal.access_audit.object_ids records returned IDs.
        cur.execute(
            """
            SELECT EXISTS (
              SELECT 1 FROM information_schema.columns
              WHERE table_schema = 'portal'
                AND table_name = 'semantic_entity'
                AND column_name = 'audit_object_id_key'
            )
            """
        )
        if bool(cur.fetchone()[0]):
            for entity_code, id_key in AUDIT_OBJECT_ID_KEYS.items():
                cur.execute(
                    """
                    UPDATE portal.semantic_entity
                    SET audit_object_id_key = %s
                    WHERE namespace = %s
                      AND code = %s
                      AND audit_object_id_key IS DISTINCT FROM %s
                    """,
                    (id_key, OMICS_NAMESPACE, entity_code, id_key),
                )
        count += seed_views_and_dashboards(cur)
    conn.commit()
    return count


# Role that receives every permission an omics request requires, matching how GoliathApp's
# seed_platform_nav_tree.sql grants inv.stock.* to organization admins.
OMICS_REQUEST_PERMISSION_ROLE = "organization_admin"


def request_permissions() -> list[str]:
    """Distinct permissions named by omics semantic requests, in a stable order."""
    return sorted({req.required_permission for req in SEMANTIC_REQUESTS if req.required_permission})


def ensure_request_permissions(cur) -> None:
    """Register the permissions omics requests require and grant them to organization admins.

    portal.sp_semantic_run checks required_permission against RBAC.Permissions. Without these
    rows every omics.* request returns "permission denied" for every user. New permissions
    reuse the anchor (Meta object + meta.permission_anchor operation) that GoliathApp's
    platform permissions already use; the seed fails if that anchor does not exist yet.
    """
    names = request_permissions()
    if not names:
        return
    cur.execute(
        """
        SELECT p."ObjID", p."OperationID"
        FROM "RBAC"."Permissions" p
        INNER JOIN "Meta"."Operations" op ON op."ID" = p."OperationID"
        WHERE op."Name" = 'meta.permission_anchor'
        ORDER BY p."ID"
        LIMIT 1
        """
    )
    anchor = cur.fetchone()
    if not anchor:
        raise RuntimeError(
            "GoliathApp permission anchor missing; run GoliathApp seed_platform_nav_tree.sql before "
            "goliath-omics-seed-semantic"
        )
    obj_id, op_id = int(anchor[0]), int(anchor[1])
    for name in names:
        cur.execute(
            """
            INSERT INTO "RBAC"."Permissions" ("Name", "ObjID", "OperationID")
            SELECT %s, %s, %s
            WHERE NOT EXISTS (SELECT 1 FROM "RBAC"."Permissions" p WHERE p."Name" = %s)
            """,
            (name, obj_id, op_id, name),
        )
    cur.execute(
        """
        INSERT INTO "RBAC"."Role_Permissions" ("RoleID", "PermissionID")
        SELECT r."ID", p."ID"
        FROM "RBAC"."Roles" r
        INNER JOIN "RBAC"."Permissions" p ON p."Name" = ANY(%s)
        WHERE r."Name" = %s
          AND NOT EXISTS (
            SELECT 1 FROM "RBAC"."Role_Permissions" rp
            WHERE rp."RoleID" = r."ID" AND rp."PermissionID" = p."ID"
          )
        """,
        (names, OMICS_REQUEST_PERMISSION_ROLE),
    )
    cur.execute(
        "SELECT to_regprocedure('portal.sp_sync_god_architect_operator_entitlements()') IS NOT NULL"
    )
    row = cur.fetchone()
    if row and row[0]:
        cur.execute("SELECT portal.sp_sync_god_architect_operator_entitlements()")


def sync_semantic_nav_and_action_bindings(cur, entity_ids: dict[str, int]) -> None:
    """Bind /app/entities/omics/* NavTree nodes and omics workflow actions to semantic entities."""
    cur.execute(
        """
        SELECT to_regclass('portal.semantic_nav_binding') IS NOT NULL
           AND to_regclass('portal."NavTree"') IS NOT NULL
        """
    )
    row = cur.fetchone()
    if row and row[0]:
        for entity in SEMANTIC_CATALOG:
            entity_id = entity_ids.get(entity.code)
            if entity_id is None:
                continue
            node_path = f"/app/entities/{entity.namespace}/{entity.code}"
            cur.execute(
                'SELECT "ID" FROM portal."NavTree" WHERE "NodePath" = %s LIMIT 1',
                (node_path,),
            )
            nav_row = cur.fetchone()
            if nav_row is None:
                continue
            nav_tree_id = int(nav_row[0])
            list_req_code = f"{entity.namespace}.{entity.code}.list"
            cur.execute(
                """
                SELECT id, required_permission
                FROM portal.semantic_request
                WHERE request_code = %s AND version = '1'
                LIMIT 1
                """,
                (list_req_code,),
            )
            req_row = cur.fetchone()
            request_id = int(req_row[0]) if req_row is not None else None
            perm_code = (
                str(req_row[1])
                if req_row is not None and len(req_row) > 1 and req_row[1]
                else (
                    "omics.lab_inventory.read"
                    if entity.code == "lab_reagent"
                    else "omics.clinical.read"
                )
            )
            cur.execute(
                """
                SELECT id FROM portal.semantic_nav_binding
                WHERE nav_tree_id = %s
                LIMIT 1
                """,
                (nav_tree_id,),
            )
            existing = cur.fetchone()
            if existing is None:
                cur.execute(
                    """
                    INSERT INTO portal.semantic_nav_binding (
                      entity_id, request_id, nav_tree_id, permission_code
                    )
                    VALUES (%s, %s, %s, %s)
                    """,
                    (entity_id, request_id, nav_tree_id, perm_code),
                )
            else:
                cur.execute(
                    """
                    UPDATE portal.semantic_nav_binding
                    SET entity_id = %s,
                        request_id = COALESCE(%s, request_id),
                        permission_code = %s
                    WHERE id = %s
                    """,
                    (entity_id, request_id, perm_code, int(existing[0])),
                )

    cur.execute(
        """
        SELECT to_regclass('portal.semantic_action_binding') IS NOT NULL
           AND to_regclass('wf.workflow_action') IS NOT NULL
        """
    )
    row = cur.fetchone()
    if row and row[0] and "study" in entity_ids:
        study_entity_id = entity_ids["study"]
        cur.execute(
            """
            INSERT INTO portal.semantic_action_binding (workflow_action_id, entity_id)
            SELECT a.id, %s
            FROM wf.workflow_action a
            WHERE a.action_name = 'study.request_start'
            ON CONFLICT (workflow_action_id, entity_id) DO NOTHING
            """,
            (study_entity_id,),
        )
        cur.execute(
            """
            UPDATE wf.workflow_action
            SET semantic_entity_id = %s
            WHERE action_name = 'study.request_start'
              AND semantic_entity_id IS DISTINCT FROM %s
            """,
            (study_entity_id, study_entity_id),
        )


def grant_entity_class_read(cur) -> None:
    """Keep access for roles that run omics requests now that entities map to Meta classes.

    Uses GoliathApp's grant (same transaction as the mapping) and fails the seed if any
    user/scope/request combination would still lose access.
    """
    cur.execute("SELECT to_regprocedure('\"Meta\".sp_grant_semantic_entity_class_read(text)') IS NOT NULL")
    row = cur.fetchone()
    if not (row and row[0]):
        return
    cur.execute('SELECT * FROM "Meta".sp_grant_semantic_entity_class_read(%s)', (OMICS_NAMESPACE,))
    cur.execute("SELECT count(*) FROM portal.fn_semantic_entity_class_read_gaps(%s)", (OMICS_NAMESPACE,))
    gaps = cur.fetchone()
    if gaps and int(gaps[0]) > 0:
        raise RuntimeError(f"{OMICS_NAMESPACE}: {gaps[0]} user/scope/request combinations would lose access")


def main() -> int:
    if not os.environ.get("PGHOST"):
        print("Set PGHOST/PGDATABASE/PGUSER for goliath-omics-seed-semantic", file=sys.stderr)
        return 2
    with _connect() as conn:
        n = seed(conn)
    print(f"Seeded {n} omics semantic registry objects")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
