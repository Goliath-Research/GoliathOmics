-- 40_omics_nav_rbac_and_delete_locks.sql
--
-- Aligns GoliathOmics with GoliathApp's inheritable NavTree RBAC and typed-enum
-- Meta DeletePolicy locks:
--   1. Ensures Omics clinical & lab-inventory permissions exist and are granted to
--      organization_admin (mirrored to god_architect).
--   2. Establishes /app/entities/omics as an inheritable branch node over all
--      /app/entities/omics/* entity leaves, attaches RequiredReadPermission /
--      RequiredWritePermission (with leaf override on lab_reagent), grants
--      inheritable write access to organization_admin & god_architect across all
--      active organization scopes, and removes the orphaned legacy 'Clinical data'
--      node whose NodePath is NULL.
--   3. Applies HIPAA-aligned Meta.Classes."DeletePolicy" locks using the native
--      portal.meta_delete_policy ENUM ('no_delete' for immutable attestation and
--      erasure classes; 'soft_delete' for clinical/research PHI & specimen classes).
--
-- Idempotent: safe to re-run after GoliathApp apply_schema.sh and files 01-39.

SET client_min_messages = warning;

DO $omics_nav_and_locks$
DECLARE
  v_anchor_class_id integer;
  v_anchor_obj_id integer;
  v_anchor_op_id integer;
  v_perm_name text;
  v_perm_id integer;
  v_role_admin integer;
  v_role_god integer;
  v_scope integer;
  v_entities_id integer;
  v_omics_branch_id integer;
  v_omics_info_id integer;
  v_has_enum_nav boolean;
  v_has_enum_policy boolean;
BEGIN
  -- ── 1. Ensure Omics permissions exist & are held by organization_admin ────────────────
  SELECT c."ID" INTO v_anchor_class_id
  FROM "Meta"."Classes" c
  WHERE c."Name" = 'portal/NavNode'
  LIMIT 1;

  IF v_anchor_class_id IS NOT NULL THEN
    SELECT o."ID" INTO v_anchor_obj_id FROM "Meta"."Objs" o ORDER BY o."ID" LIMIT 1;
    IF v_anchor_obj_id IS NULL THEN
      INSERT INTO "Meta"."Objs" ("ClassID") VALUES (v_anchor_class_id)
      RETURNING "ID" INTO v_anchor_obj_id;
    END IF;

    SELECT op."ID" INTO v_anchor_op_id
    FROM "Meta"."Operations" op
    WHERE op."Name" = 'meta.permission_anchor'
    LIMIT 1;
    IF v_anchor_op_id IS NULL THEN
      INSERT INTO "Meta"."Operations" ("Name", "ClassID")
      VALUES ('meta.permission_anchor', v_anchor_class_id)
      RETURNING "ID" INTO v_anchor_op_id;
    END IF;

    FOREACH v_perm_name IN ARRAY ARRAY[
      'omics.clinical.read',
      'omics.clinical.write',
      'omics.lab_inventory.read',
      'omics.lab_inventory.write'
    ]
    LOOP
      INSERT INTO "RBAC"."Permissions" ("Name", "ObjID", "OperationID")
      SELECT v_perm_name, v_anchor_obj_id, v_anchor_op_id
      WHERE NOT EXISTS (
        SELECT 1 FROM "RBAC"."Permissions" p WHERE p."Name" = v_perm_name
      );
    END LOOP;
  END IF;

  SELECT r."ID" INTO v_role_admin FROM "RBAC"."Roles" r WHERE r."Name" = 'organization_admin' LIMIT 1;
  v_role_god := CASE
    WHEN to_regprocedure('portal.fn_god_architect_role_id()') IS NOT NULL THEN portal.fn_god_architect_role_id()
    ELSE NULL
  END;

  IF v_role_admin IS NOT NULL THEN
    FOR v_perm_id IN
      SELECT p."ID"
      FROM "RBAC"."Permissions" p
      WHERE p."Name" IN (
        'omics.clinical.read',
        'omics.clinical.write',
        'omics.lab_inventory.read',
        'omics.lab_inventory.write'
      )
    LOOP
      INSERT INTO "RBAC"."Role_Permissions" ("RoleID", "PermissionID")
      SELECT v_role_admin, v_perm_id
      WHERE NOT EXISTS (
        SELECT 1 FROM "RBAC"."Role_Permissions" rp
        WHERE rp."RoleID" = v_role_admin AND rp."PermissionID" = v_perm_id
      );
    END LOOP;
  END IF;

  -- ── 2. /app/entities/omics inheritable NavTree branch & cleanup ───────────────────────
  v_has_enum_nav := (
    to_regtype('portal.nav_access_level') IS NOT NULL
    AND to_regprocedure('portal.sp_nav_set_node_permissions(text,text,text,boolean)') IS NOT NULL
    AND to_regprocedure('portal.sp_set_role_nav_access(integer,integer,integer,portal.nav_access_level,portal.access_effect,boolean)') IS NOT NULL
  );

  SELECT n."ID" INTO v_entities_id
  FROM portal."NavTree" n
  WHERE n."NodePath" = '/app/entities'
  LIMIT 1;

  IF v_entities_id IS NOT NULL THEN
    SELECT ni."Id" INTO v_omics_info_id
    FROM portal."NodeInfos" ni
    WHERE ni."Name" = 'platform.nav.semantic_entity:omics.root'
    LIMIT 1;
    IF v_omics_info_id IS NULL THEN
      INSERT INTO portal."NodeInfos" ("Name", "Singleton", "FrameKey")
      VALUES ('platform.nav.semantic_entity:omics.root', true, 'semantic_entity')
      RETURNING "Id" INTO v_omics_info_id;
    ELSE
      UPDATE portal."NodeInfos" ni
      SET "FrameKey" = 'semantic_entity'
      WHERE ni."Id" = v_omics_info_id
        AND ni."FrameKey" IS DISTINCT FROM 'semantic_entity';
    END IF;

    SELECT n."ID" INTO v_omics_branch_id
    FROM portal."NavTree" n
    WHERE n."NodePath" = '/app/entities/omics'
    LIMIT 1;

    IF v_omics_branch_id IS NULL THEN
      SELECT node_id INTO v_omics_branch_id
      FROM portal.sp_nav_register_node(
        v_entities_id,
        'Omics',
        5::smallint,
        v_omics_info_id,
        '/app/entities/omics',
        '0010.0085.0005'
      );
    ELSE
      UPDATE portal."NavTree" n
      SET "ParentID" = v_entities_id,
          "Caption" = 'Omics',
          "Seq" = 5::smallint,
          "InfoID" = v_omics_info_id,
          "SortPath" = '0010.0085.0005'
      WHERE n."ID" = v_omics_branch_id
        AND (
          n."ParentID" IS DISTINCT FROM v_entities_id
          OR n."Caption" IS DISTINCT FROM 'Omics'
          OR n."Seq" IS DISTINCT FROM 5::smallint
          OR n."InfoID" IS DISTINCT FROM v_omics_info_id
          OR n."SortPath" IS DISTINCT FROM '0010.0085.0005'
        );
    END IF;

    -- Parent all /app/entities/omics/* leaves under the /app/entities/omics branch.
    UPDATE portal."NavTree" n
    SET "ParentID" = v_omics_branch_id
    WHERE n."NodePath" LIKE '/app/entities/omics/%'
      AND n."ParentID" IS DISTINCT FROM v_omics_branch_id;

    -- Clean up orphaned legacy 'Clinical data' root node (NodePath IS NULL) now that /app/entities/omics exists.
    DELETE FROM portal."Role2Node" rn
    USING portal."NavTree" n
    WHERE rn."NodeId" = n."ID"
      AND n."Caption" = 'Clinical data'
      AND n."NodePath" IS NULL;

    DELETE FROM portal."NavTree" n
    WHERE n."Caption" = 'Clinical data'
      AND n."NodePath" IS NULL;

    IF v_has_enum_nav THEN
      PERFORM portal.sp_nav_set_node_permissions(
        '/app/entities/omics',
        'omics.clinical.read',
        'omics.clinical.write',
        true
      );
      IF EXISTS (
        SELECT 1 FROM portal."NavTree" n WHERE n."NodePath" = '/app/entities/omics/lab_reagent'
      ) THEN
        PERFORM portal.sp_nav_set_node_permissions(
          '/app/entities/omics/lab_reagent',
          'omics.lab_inventory.read',
          'omics.lab_inventory.write',
          true
        );
      END IF;

      FOR v_scope IN
        SELECT s."ScopeID"
        FROM "RBAC"."Scopes" s
        WHERE s."ScopeType" = 'organization' AND COALESCE(s."Active", true)
      LOOP
        IF v_role_admin IS NOT NULL THEN
          PERFORM portal.sp_set_role_nav_access(
            v_role_admin,
            v_omics_branch_id,
            v_scope,
            'write'::portal.nav_access_level,
            'allow'::portal.access_effect,
            true
          );
        END IF;
        IF v_role_god IS NOT NULL THEN
          PERFORM portal.sp_set_role_nav_access(
            v_role_god,
            v_omics_branch_id,
            v_scope,
            'write'::portal.nav_access_level,
            'allow'::portal.access_effect,
            true
          );
        END IF;
      END LOOP;
    END IF;
  END IF;

  IF to_regprocedure('portal.sp_sync_god_architect_operator_entitlements()') IS NOT NULL THEN
    PERFORM portal.sp_sync_god_architect_operator_entitlements();
  END IF;

  -- ── 3. HIPAA Meta DeletePolicy locks (native portal.meta_delete_policy enum) ────────────
  v_has_enum_policy := (
    to_regtype('portal.meta_delete_policy') IS NOT NULL
    AND EXISTS (
      SELECT 1
      FROM information_schema.columns
      WHERE table_schema = 'Meta'
        AND table_name = 'Classes'
        AND column_name = 'DeletePolicy'
    )
  );

  IF v_has_enum_policy THEN
    -- Immutable audit/attestation/erasure classes: never physically or softly deleted.
    UPDATE "Meta"."Classes" c
    SET "DeletePolicy" = 'no_delete'::portal.meta_delete_policy
    WHERE c."Name" IN (
      'omics/ErasureRequest',
      'omics/ConsentAttestation',
      'omics/DataUseAgreement',
      'omics/InstitutionCodeAttestation'
    )
      AND (c."DeletePolicy" IS NULL OR c."DeletePolicy" < 'no_delete'::portal.meta_delete_policy);

    -- Clinical & research domain classes: retain traceability via soft_delete (+ retention purge path).
    UPDATE "Meta"."Classes" c
    SET "DeletePolicy" = 'soft_delete'::portal.meta_delete_policy
    WHERE c."Name" IN (
      'omics/Patient',
      'omics/Sample',
      'omics/Study',
      'omics/SequencingRun',
      'omics/AlignmentResult',
      'omics/LabBatch',
      'omics/Institution',
      'omics/Customer',
      'omics/Disease',
      'omics/Group',
      'omics/Lab',
      'omics/IdentifierCodePolicy'
    )
      AND (c."DeletePolicy" IS NULL OR c."DeletePolicy" < 'soft_delete'::portal.meta_delete_policy);
  END IF;
END
$omics_nav_and_locks$;
