-- Operator portal NavTree for the shared platform host (dynamic /app/entities/omics/* branch).
-- Requires GoliathApp seed_platform_nav_tree.sql (or equivalent) so /app exists.
-- Skips quietly when /app is not present (gateways without platform nav).
--
-- Semantic UI Phase 4: replaces the legacy hand-written /app/omics/* nav with dynamic
-- /app/entities/omics/<entity_code> nodes wired through portal.semantic_nav_binding.

DO $omics_nav$
DECLARE
  v_parent_app int;
  v_parent_entities int;
  v_parent_omics int;
  v_info_id int;
  v_role_admin int;
  v_role_god int;
  v_scope int;
  v_node int;
  v_entity_id int;
  v_request_id int;
  v_binding_id int;
  nav_row record;
BEGIN
  SELECT n."ID" INTO v_parent_app
  FROM portal."NavTree" n
  WHERE n."NodePath" = '/app'
  LIMIT 1;

  IF v_parent_app IS NULL THEN
    RAISE NOTICE 'platform /app nav root missing; skipping portal host omics nav (run GoliathApp seed_platform_nav_tree.sql)';
    RETURN;
  END IF;

  IF to_regprocedure('portal.sp_nav_ensure_meta_catalog()') IS NOT NULL THEN
    PERFORM portal.sp_nav_ensure_meta_catalog();
  END IF;

  SELECT ni."Id" INTO v_info_id
  FROM portal."NodeInfos" ni
  WHERE ni."Name" = 'platform.nav.entities.root'
  LIMIT 1;
  IF v_info_id IS NULL THEN
    INSERT INTO portal."NodeInfos" ("Name", "Singleton", "FrameKey")
    VALUES ('platform.nav.entities.root', true, 'semantic_entity')
    RETURNING "Id" INTO v_info_id;
  ELSE
    UPDATE portal."NodeInfos" ni
    SET "FrameKey" = 'semantic_entity'
    WHERE ni."Id" = v_info_id
      AND ni."FrameKey" IS DISTINCT FROM 'semantic_entity';
  END IF;

  SELECT n."ID" INTO v_parent_entities
  FROM portal."NavTree" n
  WHERE n."NodePath" = '/app/entities'
  LIMIT 1;

  IF v_parent_entities IS NULL THEN
    SELECT node_id INTO v_parent_entities
    FROM portal.sp_nav_register_node(
      v_parent_app,
      'Entities',
      85::smallint,
      v_info_id,
      '/app/entities',
      '0010.0085'
    );
  END IF;

  SELECT ni."Id" INTO v_info_id
  FROM portal."NodeInfos" ni
  WHERE ni."Name" = 'platform.nav.semantic_entity:omics.root'
  LIMIT 1;
  IF v_info_id IS NULL THEN
    INSERT INTO portal."NodeInfos" ("Name", "Singleton", "FrameKey")
    VALUES ('platform.nav.semantic_entity:omics.root', true, 'semantic_entity')
    RETURNING "Id" INTO v_info_id;
  END IF;

  SELECT n."ID" INTO v_parent_omics
  FROM portal."NavTree" n
  WHERE n."NodePath" = '/app/entities/omics'
  LIMIT 1;
  IF v_parent_omics IS NULL THEN
    SELECT node_id INTO v_parent_omics
    FROM portal.sp_nav_register_node(
      v_parent_entities,
      'Omics',
      5::smallint,
      v_info_id,
      '/app/entities/omics',
      '0010.0085.0005'
    );
  ELSE
    UPDATE portal."NavTree" n
    SET "ParentID" = v_parent_entities,
        "Caption" = 'Omics',
        "Seq" = 5::smallint,
        "InfoID" = v_info_id,
        "SortPath" = '0010.0085.0005'
    WHERE n."ID" = v_parent_omics
      AND (
        n."ParentID" IS DISTINCT FROM v_parent_entities
        OR n."Caption" IS DISTINCT FROM 'Omics'
        OR n."Seq" IS DISTINCT FROM 5::smallint
        OR n."InfoID" IS DISTINCT FROM v_info_id
        OR n."SortPath" IS DISTINCT FROM '0010.0085.0005'
      );
  END IF;

  CREATE TEMP TABLE _omics_entity_nav (
    entity_code text NOT NULL,
    caption text NOT NULL,
    node_path text NOT NULL,
    sort_path text NOT NULL,
    seq smallint NOT NULL,
    info_name text NOT NULL,
    permission_code text NOT NULL
  ) ON COMMIT DROP;

  INSERT INTO _omics_entity_nav (
    entity_code, caption, node_path, sort_path, seq, info_name, permission_code
  )
  VALUES
    ('customer',         'Customers',         '/app/entities/omics/customer',         '0010.0085.0010', 10, 'platform.nav.semantic_entity:omics.customer',         'omics.clinical.read'),
    ('institution',      'Institutions',      '/app/entities/omics/institution',      '0010.0085.0015', 15, 'platform.nav.semantic_entity:omics.institution',      'omics.clinical.read'),
    ('patient',          'Patients',          '/app/entities/omics/patient',          '0010.0085.0020', 20, 'platform.nav.semantic_entity:omics.patient',          'omics.clinical.read'),
    ('disease',          'Diseases',          '/app/entities/omics/disease',          '0010.0085.0025', 25, 'platform.nav.semantic_entity:omics.disease',          'omics.clinical.read'),
    ('sample',           'Samples',           '/app/entities/omics/sample',           '0010.0085.0030', 30, 'platform.nav.semantic_entity:omics.sample',           'omics.clinical.read'),
    ('group',            'Sample groups',     '/app/entities/omics/group',            '0010.0085.0035', 35, 'platform.nav.semantic_entity:omics.group',            'omics.clinical.read'),
    ('lab',              'Labs',              '/app/entities/omics/lab',              '0010.0085.0040', 40, 'platform.nav.semantic_entity:omics.lab',              'omics.clinical.read'),
    ('lab_batch',        'Lab batches',       '/app/entities/omics/lab_batch',        '0010.0085.0045', 45, 'platform.nav.semantic_entity:omics.lab_batch',        'omics.clinical.read'),
    ('lab_reagent',      'Lab reagents',      '/app/entities/omics/lab_reagent',      '0010.0085.0050', 50, 'platform.nav.semantic_entity:omics.lab_reagent',      'omics.lab_inventory.read'),
    ('study',            'Studies',           '/app/entities/omics/study',            '0010.0085.0055', 55, 'platform.nav.semantic_entity:omics.study',            'omics.clinical.read'),
    ('sequencing_run',   'Sequencing runs',   '/app/entities/omics/sequencing_run',   '0010.0085.0060', 60, 'platform.nav.semantic_entity:omics.sequencing_run',   'omics.clinical.read'),
    ('alignment_result', 'Alignment results', '/app/entities/omics/alignment_result', '0010.0085.0065', 65, 'platform.nav.semantic_entity:omics.alignment_result', 'omics.clinical.read');

  FOR nav_row IN SELECT * FROM _omics_entity_nav ORDER BY sort_path
  LOOP
    SELECT ni."Id" INTO v_info_id
    FROM portal."NodeInfos" ni
    WHERE ni."Name" = nav_row.info_name
    LIMIT 1;
    IF v_info_id IS NULL THEN
      INSERT INTO portal."NodeInfos" ("Name", "Singleton", "FrameKey")
      VALUES (nav_row.info_name, true, 'semantic_entity')
      RETURNING "Id" INTO v_info_id;
    ELSE
      UPDATE portal."NodeInfos" ni
      SET "FrameKey" = 'semantic_entity'
      WHERE ni."Id" = v_info_id
        AND ni."FrameKey" IS DISTINCT FROM 'semantic_entity';
    END IF;

    SELECT n."ID" INTO v_node
    FROM portal."NavTree" n
    WHERE n."NodePath" = nav_row.node_path
    LIMIT 1;

    IF v_node IS NULL THEN
      SELECT node_id INTO v_node
      FROM portal.sp_nav_register_node(
        v_parent_omics,
        nav_row.caption,
        nav_row.seq,
        v_info_id,
        nav_row.node_path,
        nav_row.sort_path
      );
    ELSE
      UPDATE portal."NavTree" n
      SET "InfoID" = v_info_id,
          "ParentID" = v_parent_omics,
          "Caption" = nav_row.caption,
          "Seq" = nav_row.seq
      WHERE n."ID" = v_node
        AND (
          n."InfoID" IS DISTINCT FROM v_info_id
          OR n."ParentID" IS DISTINCT FROM v_parent_omics
          OR n."Caption" IS DISTINCT FROM nav_row.caption
          OR n."Seq" IS DISTINCT FROM nav_row.seq
        );
    END IF;

    IF to_regclass('portal.semantic_nav_binding') IS NOT NULL THEN
      SELECT e.id INTO v_entity_id
      FROM portal.semantic_entity e
      WHERE e.namespace = 'omics' AND e.code = nav_row.entity_code
      LIMIT 1;

      IF v_entity_id IS NOT NULL THEN
        SELECT r.id INTO v_request_id
        FROM portal.semantic_request r
        WHERE r.request_code = 'omics.' || nav_row.entity_code || '.list'
          AND r.version = '1'
        LIMIT 1;

        SELECT nb.id INTO v_binding_id
        FROM portal.semantic_nav_binding nb
        WHERE nb.nav_tree_id = v_node
        LIMIT 1;

        IF v_binding_id IS NULL THEN
          INSERT INTO portal.semantic_nav_binding (
            entity_id, request_id, nav_tree_id, permission_code
          )
          VALUES (v_entity_id, v_request_id, v_node, nav_row.permission_code);
        ELSE
          UPDATE portal.semantic_nav_binding
          SET entity_id = v_entity_id,
              request_id = COALESCE(v_request_id, request_id),
              permission_code = nav_row.permission_code
          WHERE id = v_binding_id;
        END IF;
      END IF;
    END IF;
  END LOOP;

  -- Remove legacy hand-written /app/omics/* nodes once dynamic /app/entities/omics/* nodes exist.
  IF EXISTS (
    SELECT 1 FROM portal."NavTree" n WHERE n."NodePath" LIKE '/app/entities/omics/%'
  ) THEN
    DELETE FROM portal."Role2Node" r2n
    USING portal."NavTree" n
    WHERE r2n."NodeId" = n."ID"
      AND n."NodePath" LIKE '/app/omics%';

    DELETE FROM portal.semantic_nav_binding nb
    USING portal."NavTree" n
    WHERE nb.nav_tree_id = n."ID"
      AND n."NodePath" LIKE '/app/omics%';

    DELETE FROM portal."NavTree"
    WHERE "NodePath" LIKE '/app/omics/%';

    DELETE FROM portal."NavTree"
    WHERE "NodePath" = '/app/omics';
  END IF;

  PERFORM nav_id FROM portal.sp_nav_backfill_meta(false);

  SELECT role_row."ID" INTO v_role_admin
  FROM "RBAC"."Roles" role_row
  WHERE role_row."Name" = 'organization_admin'
  LIMIT 1;
  v_role_god := portal.fn_god_architect_role_id();

  FOR v_scope IN
    SELECT s."ScopeID"
    FROM "RBAC"."Scopes" s
    WHERE s."ScopeType" = 'organization' AND COALESCE(s."Active", true)
  LOOP
    IF to_regprocedure('portal.sp_set_role_nav_access(integer,integer,integer,portal.nav_access_level,portal.access_effect,boolean)') IS NOT NULL THEN
      IF v_role_admin IS NOT NULL THEN
        PERFORM portal.sp_set_role_nav_access(
          v_role_admin, v_parent_omics, v_scope,
          'write'::portal.nav_access_level, 'allow'::portal.access_effect, true
        );
      END IF;
      IF v_role_god IS NOT NULL THEN
        PERFORM portal.sp_set_role_nav_access(
          v_role_god, v_parent_omics, v_scope,
          'write'::portal.nav_access_level, 'allow'::portal.access_effect, true
        );
      END IF;
    ELSE
      FOR v_node IN
        SELECT n."ID"
        FROM portal."NavTree" n
        WHERE n."NodePath" = '/app/entities'
           OR n."NodePath" = '/app/entities/omics'
           OR n."NodePath" LIKE '/app/entities/omics/%'
      LOOP
        IF v_role_admin IS NOT NULL THEN
          PERFORM portal.sp_grant_role_nav_node(v_role_admin, v_node, v_scope);
        END IF;
        IF v_role_god IS NOT NULL THEN
          PERFORM portal.sp_grant_role_nav_node(v_role_god, v_node, v_scope);
        END IF;
      END LOOP;
    END IF;
  END LOOP;

  IF to_regprocedure('portal.sp_sync_god_architect_operator_entitlements()') IS NOT NULL THEN
    PERFORM portal.sp_sync_god_architect_operator_entitlements();
  END IF;
END
$omics_nav$;
