-- 01_omics_identity_vault.sql
--
-- HIPAA Phase G: O18 — Separate Identity Vault Schema (Option 3 only).
--
-- DEPLOYMENT BOUNDARY (CRITICAL):
--   * Apply ONLY to a dedicated, separate PostgreSQL Identity Vault database
--     hosted on BAA-covered infrastructure (e.g., Neon Scale with BAA or
--     BAA-covered PostgreSQL) running GoliathApp's platform schema.
--   * NEVER register in scripts/domain_schema_order.sh or
--     workflow_engine/sql_pg/apply_schema.sh for the results-tier database.
--   * The results-tier database MUST NEVER contain omics_vault tables,
--     vault Meta classes, or direct-identifier columns.
--
-- Contents:
--   * Schema: omics_vault (self-contained on top of GoliathApp schema; no
--     dependency on omics_clinical).
--   * Meta classes (all AuditReads = true, all actions ImplKind = 'sql',
--     all timestamps UTC timestamptz):
--       1. omics/VaultSubject
--            Identifier fields (full_name, date_of_birth, mrn, email, phone,
--            external_identifier) ALL marked "Meta"."Fields"."Sensitivity" =
--            'restricted' so plaintext NEVER enters "Meta"."ObjValues" or
--            "Meta"."ObjValuesHistory" (G1 AES-256-GCM ciphertext only).
--            Methods: Create, Upsert, Shred (RequiresStepUp = true; invokes
--            portal.sp_session_shred_subject for crypto-shredding).
--       2. omics/StudySubject
--            Links omics/VaultSubject to an opaque cryptographically random
--            per-study subject_code validated against O22 rules (never
--            6+ consecutive decimal digits, dates, MRNs, SSNs, emails, names).
--            Method: Assign (generates opaque random code, unique per study).
--       3. omics/ReidentificationLink
--            Links (study_code, subject_code) back to omics/VaultSubject.
--            Method: Reidentify (RequiresStepUp = true, StepUpMaxAgeSeconds = 300;
--            requires step-up + non-empty PHI-free justification + optional
--            active break_glass_grant_id; fails closed if shredded; appends
--            immutable M3/M8 ledger row verified by portal.fn_ledger_verify_all()).
--       4. omics/FileNameLink
--            Maps operator original_filename (Sensitivity = 'restricted') to
--            opaque UUID object key (object_uuid_key, study_code, subject_code,
--            created_at_utc).
--            Methods: Register, Resolve (RequiresStepUp = true, audited).
--   * Append-only registered ledger: omics_vault.reidentification_audit_ledger.
--
-- Idempotent: safe to re-run on the dedicated Identity Vault database after
-- GoliathApp workflow_engine/sql_pg/apply_schema.sh.

SET client_min_messages = warning;

-- Guardrail: refuse applying Identity Vault schema onto a results-tier DB.
DO $guard_results_tier_separation$
BEGIN
  IF EXISTS (
    SELECT 1
    FROM information_schema.schemata
    WHERE schema_name = 'omics_clinical'
  ) THEN
    RAISE EXCEPTION
      'identity_vault_separation_violation: refusing to apply omics_vault onto a database containing omics_clinical (results tier)'
      USING ERRCODE = 'GS409';
  END IF;
END
$guard_results_tier_separation$;

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE SCHEMA IF NOT EXISTS omics_vault;
REVOKE ALL ON SCHEMA omics_vault FROM PUBLIC;

-- ---------------------------------------------------------------------------
-- 1. Self-contained Meta type & field registration helpers (no omics_clinical)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_vault.fn_meta_ensure_wf_type(
  p_name text,
  p_kind text,
  p_schema_json jsonb
)
RETURNS bigint
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, wf, pg_temp
AS $$
DECLARE
  v_id bigint;
BEGIN
  INSERT INTO wf.data_type AS dt (name, version, status, kind, schema_json, content_hash)
  VALUES (
    p_name,
    '1',
    'published',
    p_kind,
    p_schema_json,
    md5(p_name || '/1/' || p_schema_json::text)
  )
  ON CONFLICT ON CONSTRAINT uq_wf_data_type_name_version DO UPDATE SET
    kind = EXCLUDED.kind,
    schema_json = EXCLUDED.schema_json,
    content_hash = EXCLUDED.content_hash
  RETURNING dt.id INTO v_id;
  RETURN v_id;
END;
$$;

CREATE OR REPLACE FUNCTION omics_vault.sp_meta_upsert_class_field(
  p_class_id integer,
  p_field_name text,
  p_type_name text,
  p_type_kind text,
  p_type_schema jsonb,
  p_required boolean DEFAULT false,
  p_sensitivity text DEFAULT 'internal',
  p_description text DEFAULT NULL
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, "Meta", omics_vault, wf, pg_temp
AS $$
DECLARE
  v_type_id bigint;
  v_has_sensitivity boolean;
BEGIN
  v_type_id := omics_vault.fn_meta_ensure_wf_type(p_type_name, p_type_kind, p_type_schema);

  SELECT EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = 'Meta'
      AND table_name = 'Fields'
      AND column_name = 'Sensitivity'
  ) INTO v_has_sensitivity;

  IF v_has_sensitivity THEN
    INSERT INTO "Meta"."Fields" ("ClassID", "Name", "TypeID", "Required", "Sensitivity", "Description")
    VALUES (p_class_id, p_field_name, v_type_id, p_required, COALESCE(p_sensitivity, 'internal'), p_description)
    ON CONFLICT ("ClassID", "Name") DO UPDATE SET
      "TypeID" = EXCLUDED."TypeID",
      "Required" = EXCLUDED."Required",
      "Sensitivity" = EXCLUDED."Sensitivity",
      "Description" = COALESCE(EXCLUDED."Description", "Meta"."Fields"."Description");
  ELSE
    INSERT INTO "Meta"."Fields" ("ClassID", "Name", "TypeID", "Required", "Description")
    VALUES (p_class_id, p_field_name, v_type_id, p_required, p_description)
    ON CONFLICT ("ClassID", "Name") DO UPDATE SET
      "TypeID" = EXCLUDED."TypeID",
      "Required" = EXCLUDED."Required",
      "Description" = COALESCE(EXCLUDED."Description", "Meta"."Fields"."Description");
  END IF;
END;
$$;

-- ---------------------------------------------------------------------------
-- 2. Register Vault Meta classes, fields, Sensitivity='restricted', and SQL methods
-- ---------------------------------------------------------------------------
DO $register_o18_vault_classes$
DECLARE
  v_entity_id integer;
  v_vs_cls integer;
  v_ss_cls integer;
  v_rl_cls integer;
  v_fn_cls integer;
  v_has_audit_reads boolean;
BEGIN
  PERFORM set_config('goliath.meta_defer_view_refresh', 'on', true);

  SELECT c."ID" INTO v_entity_id
  FROM "Meta"."Classes" c
  WHERE c."Name" = 'platform/Entity'
  LIMIT 1;

  IF v_entity_id IS NULL THEN
    RAISE EXCEPTION 'platform/Entity Meta class missing; apply GoliathApp schema first'
      USING ERRCODE = 'GS404';
  END IF;

  SELECT EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = 'Meta'
      AND table_name = 'Classes'
      AND column_name = 'AuditReads'
  ) INTO v_has_audit_reads;

  -- 2a. omics/VaultSubject
  INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
  SELECT 'omics/VaultSubject', v_entity_id, 'OmicsVaultSubject'
  WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/VaultSubject');

  SELECT c."ID" INTO v_vs_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/VaultSubject' LIMIT 1;

  IF v_has_audit_reads THEN
    UPDATE "Meta"."Classes" SET "AuditReads" = true WHERE "ID" = v_vs_cls;
  END IF;

  -- All direct-identifier fields are strictly Sensitivity = 'restricted' (G1 AES-256-GCM ciphertext only).
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_vs_cls, 'Label', 'omics/vault/label', 'string',
    '{"type": "string", "minLength": 1, "maxLength": 256}'::jsonb, true, 'internal',
    'Opaque display label (subject_ref only; never an identifier)'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_vs_cls, 'full_name', 'omics/vault/restricted_text', 'string',
    '{"type": ["string", "object", "null"]}'::jsonb, false, 'restricted',
    'Subject full name (restricted; AES-256-GCM ciphertext envelope only)'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_vs_cls, 'date_of_birth', 'omics/vault/restricted_text', 'string',
    '{"type": ["string", "object", "null"]}'::jsonb, false, 'restricted',
    'Subject date of birth (restricted; AES-256-GCM ciphertext envelope only)'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_vs_cls, 'mrn', 'omics/vault/restricted_text', 'string',
    '{"type": ["string", "object", "null"]}'::jsonb, false, 'restricted',
    'Medical record number (restricted; AES-256-GCM ciphertext envelope only)'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_vs_cls, 'email', 'omics/vault/restricted_text', 'string',
    '{"type": ["string", "object", "null"]}'::jsonb, false, 'restricted',
    'Subject email address (restricted; AES-256-GCM ciphertext envelope only)'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_vs_cls, 'phone', 'omics/vault/restricted_text', 'string',
    '{"type": ["string", "object", "null"]}'::jsonb, false, 'restricted',
    'Subject phone number (restricted; AES-256-GCM ciphertext envelope only)'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_vs_cls, 'external_identifier', 'omics/vault/restricted_text', 'string',
    '{"type": ["string", "object", "null"]}'::jsonb, false, 'restricted',
    'Partner external direct identifier (restricted; AES-256-GCM ciphertext envelope only)'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_vs_cls, 'subject_ref', 'omics/vault/subject_ref', 'string',
    '{"type": "string", "minLength": 6, "maxLength": 64}'::jsonb, true, 'sensitive',
    'Opaque internal vault subject reference (never an identifier)'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_vs_cls, 'status', 'omics/vault/subject_status', 'string',
    '{"type": "string", "enum": ["ACTIVE", "SHREDDED"]}'::jsonb, true, 'internal',
    'Vault subject lifecycle status'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_vs_cls, 'created_at_utc', 'omics/vault/datetime', 'datetime',
    '{"type": "string", "format": "date-time"}'::jsonb, true, 'internal',
    'UTC creation timestamp'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_vs_cls, 'shredded_at_utc', 'omics/vault/datetime_nullable', 'datetime',
    '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false, 'internal',
    'UTC crypto-shredding timestamp (NULL while ACTIVE)'
  );

  INSERT INTO "Meta"."Methods" (
    "ClassID", "Name", "Description", "ImplKind", "ImplRef",
    "IsAbstract", "RequiresStepUp", "StepUpMaxAgeSeconds"
  )
  SELECT v_vs_cls, m.name, m.descr, 'sql', m.impl_ref, false, m.step_up, m.max_age
  FROM (VALUES
    (
      'Create',
      'Create a vault subject record with opaque subject_ref and restricted-field ciphertext only',
      'omics_vault.sp_vault_subject_create',
      false,
      NULL::integer
    ),
    (
      'Upsert',
      'Create or update a vault subject record (refuses updating a SHREDDED subject)',
      'omics_vault.sp_vault_subject_upsert',
      false,
      NULL::integer
    ),
    (
      'Shred',
      'Crypto-shred a vault subject via portal.sp_session_shred_subject (step-up required)',
      'omics_vault.sp_vault_subject_shred',
      true,
      300
    )
  ) AS m(name, descr, impl_ref, step_up, max_age)
  WHERE NOT EXISTS (
    SELECT 1 FROM "Meta"."Methods" x WHERE x."ClassID" = v_vs_cls AND x."Name" = m.name
  );

  UPDATE "Meta"."Methods"
  SET "ImplKind" = 'sql',
      "RequiresStepUp" = true,
      "StepUpMaxAgeSeconds" = COALESCE("StepUpMaxAgeSeconds", 300)
  WHERE "ClassID" = v_vs_cls AND "Name" = 'Shred';

  -- 2b. omics/StudySubject
  INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
  SELECT 'omics/StudySubject', v_entity_id, 'OmicsStudySubject'
  WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StudySubject');

  SELECT c."ID" INTO v_ss_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StudySubject' LIMIT 1;

  IF v_has_audit_reads THEN
    UPDATE "Meta"."Classes" SET "AuditReads" = true WHERE "ID" = v_ss_cls;
  END IF;

  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_ss_cls, 'Label', 'omics/vault/label', 'string',
    '{"type": "string", "minLength": 1, "maxLength": 256}'::jsonb, true, 'internal',
    'Opaque study subject label (study_code:subject_code)'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_ss_cls, 'vault_subject_id', 'omics/vault/ref_vault_subject', 'int',
    '{"type": "integer", "x-goliath-relation": {"class": "omics/VaultSubject", "key": "vault_subject_id"}}'::jsonb,
    true, 'sensitive', 'Relation to omics/VaultSubject'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_ss_cls, 'study_code', 'omics/vault/study_code', 'string',
    '{"type": "string", "minLength": 2, "maxLength": 64}'::jsonb, true, 'internal',
    'Study identifier code'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_ss_cls, 'subject_code', 'omics/vault/subject_code', 'string',
    '{"type": "string", "minLength": 6, "maxLength": 64}'::jsonb, true, 'sensitive',
    'Opaque cryptographically random per-study subject code (O22 validated)'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_ss_cls, 'assigned_at_utc', 'omics/vault/datetime', 'datetime',
    '{"type": "string", "format": "date-time"}'::jsonb, true, 'internal',
    'UTC timestamp when the study subject code was assigned'
  );

  INSERT INTO "Meta"."Methods" (
    "ClassID", "Name", "Description", "ImplKind", "ImplRef",
    "IsAbstract", "RequiresStepUp", "StepUpMaxAgeSeconds"
  )
  SELECT v_ss_cls, 'Assign',
         'Assign a cryptographically random O22-compliant opaque subject code to a vault subject for a study',
         'sql', 'omics_vault.sp_study_subject_assign', false, false, NULL::integer
  WHERE NOT EXISTS (
    SELECT 1 FROM "Meta"."Methods" x WHERE x."ClassID" = v_ss_cls AND x."Name" = 'Assign'
  );

  -- 2c. omics/ReidentificationLink
  INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
  SELECT 'omics/ReidentificationLink', v_entity_id, 'OmicsReidentificationLink'
  WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ReidentificationLink');

  SELECT c."ID" INTO v_rl_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ReidentificationLink' LIMIT 1;

  IF v_has_audit_reads THEN
    UPDATE "Meta"."Classes" SET "AuditReads" = true WHERE "ID" = v_rl_cls;
  END IF;

  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_rl_cls, 'Label', 'omics/vault/label', 'string',
    '{"type": "string", "minLength": 1, "maxLength": 256}'::jsonb, true, 'internal',
    'Opaque re-identification link label'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_rl_cls, 'study_subject_id', 'omics/vault/ref_study_subject', 'int',
    '{"type": "integer", "x-goliath-relation": {"class": "omics/StudySubject", "key": "study_subject_id"}}'::jsonb,
    true, 'sensitive', 'Relation to omics/StudySubject'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_rl_cls, 'vault_subject_id', 'omics/vault/ref_vault_subject', 'int',
    '{"type": "integer", "x-goliath-relation": {"class": "omics/VaultSubject", "key": "vault_subject_id"}}'::jsonb,
    true, 'sensitive', 'Relation to omics/VaultSubject'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_rl_cls, 'study_code', 'omics/vault/study_code', 'string',
    '{"type": "string", "minLength": 2, "maxLength": 64}'::jsonb, true, 'internal',
    'Study code'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_rl_cls, 'subject_code', 'omics/vault/subject_code', 'string',
    '{"type": "string", "minLength": 6, "maxLength": 64}'::jsonb, true, 'sensitive',
    'Opaque study subject code'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_rl_cls, 'created_at_utc', 'omics/vault/datetime', 'datetime',
    '{"type": "string", "format": "date-time"}'::jsonb, true, 'internal',
    'UTC creation timestamp'
  );

  INSERT INTO "Meta"."Methods" (
    "ClassID", "Name", "Description", "ImplKind", "ImplRef",
    "IsAbstract", "RequiresStepUp", "StepUpMaxAgeSeconds"
  )
  SELECT v_rl_cls, 'Reidentify',
         'Resolve a coded (study_code, subject_code) back to omics/VaultSubject (step-up + justification + audited ledger; optional break-glass grant)',
         'sql', 'omics_vault.sp_reidentification_link_reidentify', false, true, 300
  WHERE NOT EXISTS (
    SELECT 1 FROM "Meta"."Methods" x WHERE x."ClassID" = v_rl_cls AND x."Name" = 'Reidentify'
  );

  UPDATE "Meta"."Methods"
  SET "ImplKind" = 'sql',
      "RequiresStepUp" = true,
      "StepUpMaxAgeSeconds" = COALESCE("StepUpMaxAgeSeconds", 300)
  WHERE "ClassID" = v_rl_cls AND "Name" = 'Reidentify';

  -- 2d. omics/FileNameLink
  INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
  SELECT 'omics/FileNameLink', v_entity_id, 'OmicsFileNameLink'
  WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/FileNameLink');

  SELECT c."ID" INTO v_fn_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/FileNameLink' LIMIT 1;

  IF v_has_audit_reads THEN
    UPDATE "Meta"."Classes" SET "AuditReads" = true WHERE "ID" = v_fn_cls;
  END IF;

  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_fn_cls, 'Label', 'omics/vault/label', 'string',
    '{"type": "string", "minLength": 1, "maxLength": 256}'::jsonb, true, 'internal',
    'Opaque UUID object key label (never the original filename)'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_fn_cls, 'original_filename', 'omics/vault/restricted_text', 'string',
    '{"type": ["string", "object", "null"]}'::jsonb, false, 'restricted',
    'Operator original filename (restricted; AES-256-GCM ciphertext envelope only)'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_fn_cls, 'object_uuid_key', 'omics/vault/object_uuid_key', 'string',
    '{"type": "string", "minLength": 36, "maxLength": 256}'::jsonb, true, 'internal',
    'Opaque UUID v4 object key stored in external object storage and results tier'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_fn_cls, 'study_code', 'omics/vault/study_code', 'string',
    '{"type": "string", "minLength": 2, "maxLength": 64}'::jsonb, true, 'internal',
    'Study code'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_fn_cls, 'subject_code', 'omics/vault/subject_code', 'string',
    '{"type": "string", "minLength": 6, "maxLength": 64}'::jsonb, true, 'sensitive',
    'Opaque study subject code'
  );
  PERFORM omics_vault.sp_meta_upsert_class_field(
    v_fn_cls, 'created_at_utc', 'omics/vault/datetime', 'datetime',
    '{"type": "string", "format": "date-time"}'::jsonb, true, 'internal',
    'UTC creation timestamp'
  );

  INSERT INTO "Meta"."Methods" (
    "ClassID", "Name", "Description", "ImplKind", "ImplRef",
    "IsAbstract", "RequiresStepUp", "StepUpMaxAgeSeconds"
  )
  SELECT v_fn_cls, m.name, m.descr, 'sql', m.impl_ref, false, m.step_up, m.max_age
  FROM (VALUES
    (
      'Register',
      'Register a mapping from an opaque UUID object key to a restricted original filename in the vault only',
      'omics_vault.sp_file_name_link_register',
      false,
      NULL::integer
    ),
    (
      'Resolve',
      'Resolve an opaque UUID object key back to its vault FileNameLink Meta object (step-up + justification + audited)',
      'omics_vault.sp_file_name_link_resolve',
      true,
      300
    )
  ) AS m(name, descr, impl_ref, step_up, max_age)
  WHERE NOT EXISTS (
    SELECT 1 FROM "Meta"."Methods" x WHERE x."ClassID" = v_fn_cls AND x."Name" = m.name
  );

  UPDATE "Meta"."Methods"
  SET "ImplKind" = 'sql',
      "RequiresStepUp" = true,
      "StepUpMaxAgeSeconds" = COALESCE("StepUpMaxAgeSeconds", 300)
  WHERE "ClassID" = v_fn_cls AND "Name" = 'Resolve';

  PERFORM "Meta".sp_backfill_all_class_hierarchies();
  PERFORM portal.sp_platform_god_architect_class_acl_sync();
END
$register_o18_vault_classes$;

-- ---------------------------------------------------------------------------
-- 3. Backing tables (metadata & opaque codes only — NEVER plaintext PHI)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_vault.vault_subject (
  vault_subject_id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  scope_id integer NOT NULL REFERENCES "RBAC"."Scopes" ("ScopeID"),
  subject_ref text NOT NULL UNIQUE,
  meta_obj_id integer NOT NULL UNIQUE REFERENCES "Meta"."Objs" ("ID"),
  status varchar(16) NOT NULL DEFAULT 'ACTIVE'
    CHECK (status IN ('ACTIVE', 'SHREDDED')),
  created_by_user_id integer NOT NULL REFERENCES "RBAC"."Users" ("ID"),
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  updated_at_utc timestamptz NOT NULL DEFAULT now(),
  shredded_by_user_id integer NULL REFERENCES "RBAC"."Users" ("ID"),
  shredded_at_utc timestamptz NULL,
  CONSTRAINT "CK_omics_vault_subject_shredded_ts"
    CHECK (
      (status = 'ACTIVE' AND shredded_at_utc IS NULL)
      OR (status = 'SHREDDED' AND shredded_at_utc IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS "IX_omics_vault_subject_scope_status"
  ON omics_vault.vault_subject (scope_id, status);

REVOKE ALL ON omics_vault.vault_subject FROM PUBLIC;

CREATE TABLE IF NOT EXISTS omics_vault.study_subject (
  study_subject_id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  scope_id integer NOT NULL REFERENCES "RBAC"."Scopes" ("ScopeID"),
  vault_subject_id integer NOT NULL REFERENCES omics_vault.vault_subject (vault_subject_id),
  study_code text NOT NULL,
  subject_code text NOT NULL,
  meta_obj_id integer NOT NULL UNIQUE REFERENCES "Meta"."Objs" ("ID"),
  assigned_by_user_id integer NOT NULL REFERENCES "RBAC"."Users" ("ID"),
  assigned_at_utc timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT "UQ_omics_vault_study_subject_code" UNIQUE (study_code, subject_code),
  CONSTRAINT "UQ_omics_vault_study_subject_pair" UNIQUE (study_code, vault_subject_id)
);

CREATE INDEX IF NOT EXISTS "IX_omics_vault_study_subject_scope"
  ON omics_vault.study_subject (scope_id, study_code, subject_code);

REVOKE ALL ON omics_vault.study_subject FROM PUBLIC;

CREATE TABLE IF NOT EXISTS omics_vault.reidentification_link (
  link_id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  scope_id integer NOT NULL REFERENCES "RBAC"."Scopes" ("ScopeID"),
  study_subject_id integer NOT NULL UNIQUE REFERENCES omics_vault.study_subject (study_subject_id),
  vault_subject_id integer NOT NULL REFERENCES omics_vault.vault_subject (vault_subject_id),
  study_code text NOT NULL,
  subject_code text NOT NULL,
  meta_obj_id integer NOT NULL UNIQUE REFERENCES "Meta"."Objs" ("ID"),
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT "UQ_omics_vault_reid_study_subject" UNIQUE (study_code, subject_code)
);

CREATE INDEX IF NOT EXISTS "IX_omics_vault_reid_scope_lookup"
  ON omics_vault.reidentification_link (scope_id, study_code, subject_code);

REVOKE ALL ON omics_vault.reidentification_link FROM PUBLIC;

CREATE TABLE IF NOT EXISTS omics_vault.file_name_link (
  file_name_link_id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  scope_id integer NOT NULL REFERENCES "RBAC"."Scopes" ("ScopeID"),
  study_code text NOT NULL,
  subject_code text NOT NULL,
  object_uuid_key text NOT NULL,
  meta_obj_id integer NOT NULL UNIQUE REFERENCES "Meta"."Objs" ("ID"),
  created_by_user_id integer NOT NULL REFERENCES "RBAC"."Users" ("ID"),
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT "UQ_omics_vault_filename_study_key" UNIQUE (study_code, object_uuid_key)
);

CREATE INDEX IF NOT EXISTS "IX_omics_vault_filename_scope_subject"
  ON omics_vault.file_name_link (scope_id, study_code, subject_code);

REVOKE ALL ON omics_vault.file_name_link FROM PUBLIC;

-- ---------------------------------------------------------------------------
-- 4. Append-only M3/M8 re-identification audit ledger (registered in portal ledger)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_vault.reidentification_audit_ledger (
  audit_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  scope_id integer NOT NULL REFERENCES "RBAC"."Scopes" ("ScopeID"),
  actor_user_id integer NOT NULL REFERENCES "RBAC"."Users" ("ID"),
  actor_session_id integer NULL,
  action_kind varchar(32) NOT NULL
    CHECK (action_kind IN ('reidentify', 'file_name_resolve', 'shred')),
  study_code text NOT NULL,
  subject_code text NOT NULL,
  object_uuid_key text NULL,
  justification text NOT NULL,
  break_glass_grant_id integer NULL,
  outcome varchar(32) NOT NULL
    CHECK (outcome IN ('allowed', 'denied_shredded', 'shredded')),
  recorded_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS "IX_omics_vault_reid_audit_time"
  ON omics_vault.reidentification_audit_ledger (recorded_at_utc DESC);

CREATE INDEX IF NOT EXISTS "IX_omics_vault_reid_audit_subject"
  ON omics_vault.reidentification_audit_ledger (study_code, subject_code, recorded_at_utc DESC);

REVOKE ALL ON omics_vault.reidentification_audit_ledger FROM PUBLIC;

DO $register_vault_reid_ledger$
BEGIN
  PERFORM portal.sp_ledger_register(
    'omics_vault.reidentification_audit_ledger',
    'omics_vault.reidentification_audit_ledger'::regclass,
    'audit_id',
    'Append-only O18 identity vault re-identification, filename resolution, and crypto-shredding audit ledger'
  );
END
$register_vault_reid_ledger$;

-- ---------------------------------------------------------------------------
-- 5. O22 validation, justification hygiene, and CSPRNG opaque code generation
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_vault.fn_check_study_subject_code(p_value text)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
  v_val text := btrim(COALESCE(p_value, ''));
BEGIN
  IF v_val = '' THEN
    RETURN 'reject_empty';
  END IF;
  IF char_length(v_val) < 6 OR char_length(v_val) > 64 THEN
    RETURN 'reject_length';
  END IF;
  IF v_val ~ '\s' THEN
    RETURN 'reject_whitespace';
  END IF;
  IF v_val !~ '^[A-Za-z0-9_-]+$' THEN
    RETURN 'reject_charset';
  END IF;
  IF v_val ~* '^[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}$' THEN
    RETURN 'reject_email';
  END IF;
  IF v_val ~ '(19|20)[0-9]{2}[-_/]?(0[1-9]|1[0-2])[-_/]?(0[1-9]|[12][0-9]|3[01])' THEN
    RETURN 'reject_date_like';
  END IF;
  IF v_val ~ '^[0-9]{3}-[0-9]{2}-[0-9]{4}$' THEN
    RETURN 'reject_ssn_like';
  END IF;
  IF v_val ~ '[0-9]{6,}' THEN
    RETURN 'reject_digit_run';
  END IF;
  IF v_val ~* '^(mrn|ssn|dob|patient|name|john|jane)[-_]?[0-9]' THEN
    RETURN 'reject_identifier_prefix';
  END IF;
  RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION omics_vault.fn_generate_study_subject_code(
  p_prefix text DEFAULT 'SUB'
)
RETURNS text
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = omics_vault, public, pg_temp
AS $$
DECLARE
  -- Unambiguous Crockford-like Base32 alphabet (32 chars: 24 letters + 8 digits).
  -- Formatted as PREFIX-XXXX-XXXX-XXXX (max 4 chars per segment), so 6+ consecutive
  -- decimal digits are mathematically impossible and every code passes O22.
  c_alphabet constant text := 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
  v_prefix text := upper(regexp_replace(btrim(COALESCE(p_prefix, 'SUB')), '[^A-Za-z]', '', 'g'));
  v_bytes bytea;
  v_out text := '';
  v_idx integer;
  v_i integer;
  v_code text;
  v_rule text;
BEGIN
  IF char_length(v_prefix) < 2 OR char_length(v_prefix) > 8 THEN
    v_prefix := 'SUB';
  END IF;

  v_bytes := public.gen_random_bytes(12);
  FOR v_i IN 0..11 LOOP
    v_idx := (get_byte(v_bytes, v_i) & 31) + 1;
    v_out := v_out || substr(c_alphabet, v_idx, 1);
  END LOOP;

  v_code := v_prefix || '-' || substr(v_out, 1, 4) || '-' || substr(v_out, 5, 4) || '-' || substr(v_out, 9, 4);
  v_rule := omics_vault.fn_check_study_subject_code(v_code);
  IF v_rule IS NOT NULL THEN
    PERFORM portal.fn_semantic_raise('GS500', format('generated_subject_code_failed_o22:%s', v_rule));
  END IF;
  RETURN v_code;
END;
$$;

CREATE OR REPLACE FUNCTION omics_vault.fn_validate_justification(p_justification text)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
  v_j text := btrim(COALESCE(p_justification, ''));
BEGIN
  IF char_length(v_j) < 16 THEN
    PERFORM portal.fn_semantic_raise('GS400', 'justification_required: must be at least 16 characters');
  END IF;
  IF char_length(v_j) > 500 THEN
    PERFORM portal.fn_semantic_raise('GS400', 'justification_too_long: maximum 500 characters');
  END IF;
  -- Reject raw PHI accidentally pasted into free-text justification.
  IF v_j ~ '[0-9]{3}-[0-9]{2}-[0-9]{4}' THEN
    PERFORM portal.fn_semantic_raise('GS400', 'justification_contains_phi_pattern:ssn');
  END IF;
  IF v_j ~* '[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}' THEN
    PERFORM portal.fn_semantic_raise('GS400', 'justification_contains_phi_pattern:email');
  END IF;
  IF v_j ~ '[0-9]{9,}' THEN
    PERFORM portal.fn_semantic_raise('GS400', 'justification_contains_phi_pattern:digit_run');
  END IF;
  IF v_j ~ '(19|20)[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])' THEN
    PERFORM portal.fn_semantic_raise('GS400', 'justification_contains_phi_pattern:date');
  END IF;
  RETURN v_j;
END;
$$;

CREATE OR REPLACE FUNCTION omics_vault.fn_validate_break_glass_grant(
  p_user_id integer,
  p_scope_id integer,
  p_break_glass_grant_id integer
)
RETURNS integer
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_vault, portal, pg_temp
AS $$
DECLARE
  v_grant_id integer;
BEGIN
  IF p_break_glass_grant_id IS NULL THEN
    RETURN portal.fn_active_break_glass_grant_id(p_user_id, p_scope_id);
  END IF;

  SELECT bg.grant_id
  INTO v_grant_id
  FROM portal.break_glass_grant bg
  WHERE bg.grant_id = p_break_glass_grant_id
    AND bg.grantee_user_id = p_user_id
    AND bg.scope_id = p_scope_id
    AND bg.status = 'ACTIVE'
    AND bg.starts_at_utc <= now()
    AND bg.expires_at_utc > now();

  IF v_grant_id IS NULL THEN
    PERFORM portal.fn_semantic_raise(
      'GS403',
      'break_glass_grant_invalid: grant missing, expired, revoked, or not owned by caller in active scope'
    );
  END IF;

  RETURN v_grant_id;
END;
$$;

CREATE OR REPLACE FUNCTION omics_vault.fn_vault_subject_is_shredded(
  p_vault_subject_id integer
)
RETURNS boolean
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_vault, portal, pg_temp
AS $$
DECLARE
  v_vs omics_vault.vault_subject%ROWTYPE;
  v_total_keys integer := 0;
  v_active_keys integer := 0;
BEGIN
  SELECT * INTO v_vs
  FROM omics_vault.vault_subject
  WHERE vault_subject_id = p_vault_subject_id;

  IF NOT FOUND THEN
    RETURN true;
  END IF;

  IF v_vs.status = 'SHREDDED' OR v_vs.shredded_at_utc IS NOT NULL THEN
    RETURN true;
  END IF;

  SELECT
    count(*),
    count(*) FILTER (WHERE dk.status <> 'DESTROYED')
  INTO v_total_keys, v_active_keys
  FROM portal.data_key dk
  WHERE dk.subject_ref = v_vs.subject_ref
    AND (dk.scope_id IS NULL OR dk.scope_id = v_vs.scope_id);

  IF v_total_keys > 0 AND v_active_keys = 0 THEN
    RETURN true;
  END IF;

  RETURN false;
END;
$$;

-- ---------------------------------------------------------------------------
-- 6. omics/VaultSubject SQL class methods: Create, Upsert, Shred
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_vault.sp_vault_subject_create(
  p_session_token text,
  p_subject_ref text DEFAULT NULL,
  p_encrypted_identifiers jsonb DEFAULT NULL,
  p_existing_meta_obj_id integer DEFAULT NULL
)
RETURNS TABLE (
  vault_subject_id integer,
  meta_obj_id integer,
  subject_ref text,
  status text,
  created_at_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_vault, portal, "Meta", "RBAC", cfg, public, pg_temp
AS $$
#variable_conflict use_column
DECLARE
  v_ctx record;
  v_cls_id integer;
  v_ref text;
  v_now timestamptz := now();
  v_payload jsonb;
  v_obj_id integer;
  v_vs_id integer;
  v_enc jsonb := COALESCE(p_encrypted_identifiers, '{}'::jsonb);
BEGIN
  SELECT * INTO v_ctx FROM portal.fn_session_resolve(p_session_token) LIMIT 1;
  IF v_ctx.session_id IS NULL OR COALESCE(v_ctx.revoked, false) THEN
    PERFORM portal.fn_semantic_raise('GS401', 'session denied');
  END IF;
  IF v_ctx.active_scope_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS403', 'active scope required');
  END IF;

  SELECT c."ID" INTO v_cls_id
  FROM "Meta"."Classes" c
  WHERE c."Name" = 'omics/VaultSubject'
  LIMIT 1;
  IF v_cls_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS404', 'omics/VaultSubject Meta class not registered');
  END IF;

  v_ref := NULLIF(btrim(COALESCE(p_subject_ref, '')), '');
  IF v_ref IS NULL THEN
    v_ref := omics_vault.fn_generate_study_subject_code('VS');
  ELSIF omics_vault.fn_check_study_subject_code(v_ref) IS NOT NULL THEN
    PERFORM portal.fn_semantic_raise('GS400', 'subject_ref must be an opaque non-identifying code');
  END IF;

  PERFORM set_config('goliath.actor_user_id', v_ctx.user_id::text, true);
  PERFORM set_config('goliath.actor_session_id', v_ctx.session_id::text, true);

  IF p_existing_meta_obj_id IS NOT NULL THEN
    IF NOT EXISTS (
      SELECT 1
      FROM "Meta"."Objs" o
      WHERE o."ID" = p_existing_meta_obj_id
        AND o."ClassID" = v_cls_id
    ) THEN
      PERFORM portal.fn_semantic_raise('GS404', 'existing_meta_obj_id is not an omics/VaultSubject');
    END IF;
    v_obj_id := p_existing_meta_obj_id;
  ELSE
    -- Restricted identifier fields write NULL unless caller supplies valid G1 $goliath_enc=v1
    -- ciphertext envelopes (GoliathApp trigger rejects any plaintext restricted value).
    v_payload := jsonb_build_object(
      'Label', v_ref,
      'subject_ref', v_ref,
      'status', 'ACTIVE',
      'created_at_utc', to_char(v_now AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'),
      'shredded_at_utc', NULL,
      'full_name', v_enc -> 'full_name',
      'date_of_birth', v_enc -> 'date_of_birth',
      'mrn', v_enc -> 'mrn',
      'email', v_enc -> 'email',
      'phone', v_enc -> 'phone',
      'external_identifier', v_enc -> 'external_identifier'
    );
    v_obj_id := "Meta".sp_obj_insert(v_cls_id, v_payload);
  END IF;

  INSERT INTO portal."ScopedMetaObjects" ("ObjID", "ScopeID")
  VALUES (v_obj_id, v_ctx.active_scope_id)
  ON CONFLICT DO NOTHING;

  INSERT INTO omics_vault.vault_subject (
    scope_id, subject_ref, meta_obj_id, status, created_by_user_id, created_at_utc, updated_at_utc
  ) VALUES (
    v_ctx.active_scope_id, v_ref, v_obj_id, 'ACTIVE', v_ctx.user_id, v_now, v_now
  )
  RETURNING omics_vault.vault_subject.vault_subject_id INTO v_vs_id;

  RETURN QUERY SELECT v_vs_id, v_obj_id, v_ref, 'ACTIVE'::text, v_now;
END;
$$;

CREATE OR REPLACE FUNCTION omics_vault.sp_vault_subject_upsert(
  p_session_token text,
  p_subject_ref text,
  p_encrypted_identifiers jsonb DEFAULT NULL
)
RETURNS TABLE (
  vault_subject_id integer,
  meta_obj_id integer,
  subject_ref text,
  status text,
  created_at_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_vault, portal, "Meta", "RBAC", cfg, public, pg_temp
AS $$
#variable_conflict use_column
DECLARE
  v_ctx record;
  v_existing omics_vault.vault_subject%ROWTYPE;
  v_now timestamptz := now();
  v_enc jsonb := COALESCE(p_encrypted_identifiers, '{}'::jsonb);
  v_patch jsonb;
BEGIN
  SELECT * INTO v_ctx FROM portal.fn_session_resolve(p_session_token) LIMIT 1;
  IF v_ctx.session_id IS NULL OR COALESCE(v_ctx.revoked, false) THEN
    PERFORM portal.fn_semantic_raise('GS401', 'session denied');
  END IF;
  IF v_ctx.active_scope_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS403', 'active scope required');
  END IF;

  SELECT * INTO v_existing
  FROM omics_vault.vault_subject vs
  WHERE vs.subject_ref = btrim(COALESCE(p_subject_ref, ''))
    AND vs.scope_id = v_ctx.active_scope_id;

  IF NOT FOUND THEN
    RETURN QUERY
      SELECT * FROM omics_vault.sp_vault_subject_create(
        p_session_token, p_subject_ref, p_encrypted_identifiers, NULL
      );
    RETURN;
  END IF;

  IF v_existing.status = 'SHREDDED' THEN
    PERFORM portal.fn_semantic_raise('GS409', 'vault_subject_shredded: cannot update a shredded subject');
  END IF;

  PERFORM set_config('goliath.actor_user_id', v_ctx.user_id::text, true);
  PERFORM set_config('goliath.actor_session_id', v_ctx.session_id::text, true);

  v_patch := COALESCE("Meta".fn_merged_obj_document(v_existing.meta_obj_id), '{}'::jsonb)
    || jsonb_build_object(
      'Label', v_existing.subject_ref,
      'subject_ref', v_existing.subject_ref,
      'status', 'ACTIVE',
      'created_at_utc', to_char(v_existing.created_at_utc AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
    );
  IF v_enc ? 'full_name' THEN v_patch := v_patch || jsonb_build_object('full_name', v_enc -> 'full_name'); END IF;
  IF v_enc ? 'date_of_birth' THEN v_patch := v_patch || jsonb_build_object('date_of_birth', v_enc -> 'date_of_birth'); END IF;
  IF v_enc ? 'mrn' THEN v_patch := v_patch || jsonb_build_object('mrn', v_enc -> 'mrn'); END IF;
  IF v_enc ? 'email' THEN v_patch := v_patch || jsonb_build_object('email', v_enc -> 'email'); END IF;
  IF v_enc ? 'phone' THEN v_patch := v_patch || jsonb_build_object('phone', v_enc -> 'phone'); END IF;
  IF v_enc ? 'external_identifier' THEN v_patch := v_patch || jsonb_build_object('external_identifier', v_enc -> 'external_identifier'); END IF;

  PERFORM "Meta".sp_obj_update(v_existing.meta_obj_id, v_patch);

  UPDATE omics_vault.vault_subject
  SET updated_at_utc = v_now
  WHERE omics_vault.vault_subject.vault_subject_id = v_existing.vault_subject_id;

  RETURN QUERY
    SELECT v_existing.vault_subject_id, v_existing.meta_obj_id, v_existing.subject_ref,
           v_existing.status::text, v_existing.created_at_utc;
END;
$$;

CREATE OR REPLACE FUNCTION omics_vault.sp_vault_subject_shred(
  p_session_token text,
  p_vault_subject_id integer,
  p_reason text DEFAULT 'subject erasure',
  p_policy_obj_id integer DEFAULT NULL
)
RETURNS TABLE (
  vault_subject_id integer,
  subject_ref text,
  keys_shredded integer,
  shredded_at_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_vault, portal, "Meta", "RBAC", cfg, pg_temp
AS $$
#variable_conflict use_column
DECLARE
  v_ctx record;
  v_vs omics_vault.vault_subject%ROWTYPE;
  v_now timestamptz := now();
  v_reason text;
  v_count_ref integer := 0;
  v_count_obj integer := 0;
  v_study_code text;
  v_subject_code text;
BEGIN
  SELECT * INTO v_ctx FROM portal.fn_session_security_admin_require(p_session_token, NULL) LIMIT 1;
  PERFORM portal.sp_session_assert_method_step_up(p_session_token, 'omics/VaultSubject', 'Shred');

  v_reason := omics_vault.fn_validate_justification(COALESCE(p_reason, 'subject erasure'));

  SELECT * INTO v_vs
  FROM omics_vault.vault_subject vs
  WHERE vs.vault_subject_id = p_vault_subject_id
    AND vs.scope_id = v_ctx.active_scope_id
  FOR UPDATE;

  IF NOT FOUND THEN
    PERFORM portal.fn_semantic_raise('GS404', 'vault_subject not found in active scope');
  END IF;

  -- Invoke GoliathApp crypto-shredding for all data keys bound to this vault subject.
  SELECT count(*) INTO v_count_ref
  FROM portal.sp_session_shred_subject(
    p_session_token, v_vs.subject_ref, p_policy_obj_id, v_reason
  );

  -- Also shred any meta:obj:<id> keys bound directly to the VaultSubject Meta object.
  SELECT count(*) INTO v_count_obj
  FROM portal.sp_session_shred_subject(
    p_session_token, format('meta:obj:%s', v_vs.meta_obj_id), p_policy_obj_id, v_reason
  );

  PERFORM set_config('goliath.actor_user_id', v_ctx.user_id::text, true);
  PERFORM set_config('goliath.actor_session_id', v_ctx.session_id::text, true);

  UPDATE omics_vault.vault_subject
  SET status = 'SHREDDED',
      shredded_by_user_id = v_ctx.user_id,
      shredded_at_utc = COALESCE(omics_vault.vault_subject.shredded_at_utc, v_now),
      updated_at_utc = v_now
  WHERE omics_vault.vault_subject.vault_subject_id = v_vs.vault_subject_id
  RETURNING omics_vault.vault_subject.shredded_at_utc INTO v_now;

  PERFORM "Meta".sp_obj_update(
    v_vs.meta_obj_id,
    COALESCE("Meta".fn_merged_obj_document(v_vs.meta_obj_id), '{}'::jsonb)
    || jsonb_build_object(
      'Label', v_vs.subject_ref,
      'subject_ref', v_vs.subject_ref,
      'status', 'SHREDDED',
      'created_at_utc', to_char(v_vs.created_at_utc AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'),
      'shredded_at_utc', to_char(v_now AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
    )
  );

  SELECT ss.study_code, ss.subject_code
  INTO v_study_code, v_subject_code
  FROM omics_vault.study_subject ss
  WHERE ss.vault_subject_id = v_vs.vault_subject_id
  ORDER BY ss.study_subject_id
  LIMIT 1;

  INSERT INTO omics_vault.reidentification_audit_ledger (
    scope_id, actor_user_id, actor_session_id, action_kind,
    study_code, subject_code, object_uuid_key,
    justification, break_glass_grant_id, outcome, recorded_at_utc
  ) VALUES (
    v_ctx.active_scope_id, v_ctx.user_id, v_ctx.session_id, 'shred',
    COALESCE(v_study_code, 'VAULT'), COALESCE(v_subject_code, v_vs.subject_ref), NULL,
    v_reason, portal.fn_active_break_glass_grant_id(v_ctx.user_id, v_ctx.active_scope_id),
    'shredded', v_now
  );

  RETURN QUERY SELECT v_vs.vault_subject_id, v_vs.subject_ref, (v_count_ref + v_count_obj), v_now;
END;
$$;

-- ---------------------------------------------------------------------------
-- 7. omics/StudySubject SQL class method: Assign (CSPRNG O22 code + link)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_vault.sp_study_subject_assign(
  p_session_token text,
  p_vault_subject_id integer,
  p_study_code text,
  p_code_prefix text DEFAULT 'SUB'
)
RETURNS TABLE (
  study_subject_id integer,
  reidentification_link_id integer,
  meta_obj_id integer,
  study_code text,
  subject_code text,
  assigned_at_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_vault, portal, "Meta", "RBAC", cfg, public, pg_temp
AS $$
#variable_conflict use_column
DECLARE
  v_ctx record;
  v_vs omics_vault.vault_subject%ROWTYPE;
  v_study text := upper(btrim(COALESCE(p_study_code, '')));
  v_ss_cls integer;
  v_rl_cls integer;
  v_code text;
  v_attempt integer := 0;
  v_now timestamptz := now();
  v_ss_obj_id integer;
  v_rl_obj_id integer;
  v_ss_id integer;
  v_rl_id integer;
  v_existing record;
BEGIN
  SELECT * INTO v_ctx FROM portal.fn_session_resolve(p_session_token) LIMIT 1;
  IF v_ctx.session_id IS NULL OR COALESCE(v_ctx.revoked, false) THEN
    PERFORM portal.fn_semantic_raise('GS401', 'session denied');
  END IF;
  IF v_ctx.active_scope_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS403', 'active scope required');
  END IF;

  IF v_study = '' OR v_study !~ '^[A-Z0-9_-]{2,64}$' THEN
    PERFORM portal.fn_semantic_raise('GS400', 'study_code must match ^[A-Z0-9_-]{2,64}$');
  END IF;

  SELECT * INTO v_vs
  FROM omics_vault.vault_subject vs
  WHERE vs.vault_subject_id = p_vault_subject_id
    AND vs.scope_id = v_ctx.active_scope_id;

  IF NOT FOUND THEN
    PERFORM portal.fn_semantic_raise('GS404', 'vault_subject not found in active scope');
  END IF;

  IF omics_vault.fn_vault_subject_is_shredded(v_vs.vault_subject_id) THEN
    PERFORM portal.fn_semantic_raise('GS409', 'vault_subject_shredded: cannot assign study code to shredded subject');
  END IF;

  -- Idempotent per (study_code, vault_subject_id): return existing assignment if present.
  SELECT ss.study_subject_id, rl.link_id, ss.meta_obj_id, ss.study_code, ss.subject_code, ss.assigned_at_utc
  INTO v_existing
  FROM omics_vault.study_subject ss
  JOIN omics_vault.reidentification_link rl ON rl.study_subject_id = ss.study_subject_id
  WHERE ss.study_code = v_study
    AND ss.vault_subject_id = v_vs.vault_subject_id;

  IF FOUND THEN
    RETURN QUERY
      SELECT v_existing.study_subject_id, v_existing.link_id, v_existing.meta_obj_id,
             v_existing.study_code, v_existing.subject_code, v_existing.assigned_at_utc;
    RETURN;
  END IF;

  SELECT c."ID" INTO v_ss_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StudySubject' LIMIT 1;
  SELECT c."ID" INTO v_rl_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ReidentificationLink' LIMIT 1;
  IF v_ss_cls IS NULL OR v_rl_cls IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS404', 'vault Meta classes not registered');
  END IF;

  v_now := now();
  LOOP
    v_attempt := v_attempt + 1;
    IF v_attempt > 16 THEN
      PERFORM portal.fn_semantic_raise('GS500', 'failed to generate unique study subject code');
    END IF;
    v_code := omics_vault.fn_generate_study_subject_code(p_code_prefix);
    EXIT WHEN NOT EXISTS (
      SELECT 1 FROM omics_vault.study_subject ss
      WHERE ss.study_code = v_study AND ss.subject_code = v_code
    );
  END LOOP;

  PERFORM set_config('goliath.actor_user_id', v_ctx.user_id::text, true);
  PERFORM set_config('goliath.actor_session_id', v_ctx.session_id::text, true);

  v_ss_obj_id := "Meta".sp_obj_insert(
    v_ss_cls,
    jsonb_build_object(
      'Label', v_study || ':' || v_code,
      'vault_subject_id', v_vs.vault_subject_id,
      'study_code', v_study,
      'subject_code', v_code,
      'assigned_at_utc', to_char(v_now AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
    )
  );
  INSERT INTO portal."ScopedMetaObjects" ("ObjID", "ScopeID")
  VALUES (v_ss_obj_id, v_ctx.active_scope_id)
  ON CONFLICT DO NOTHING;

  INSERT INTO omics_vault.study_subject (
    scope_id, vault_subject_id, study_code, subject_code,
    meta_obj_id, assigned_by_user_id, assigned_at_utc
  ) VALUES (
    v_ctx.active_scope_id, v_vs.vault_subject_id, v_study, v_code,
    v_ss_obj_id, v_ctx.user_id, v_now
  )
  RETURNING omics_vault.study_subject.study_subject_id INTO v_ss_id;

  v_rl_obj_id := "Meta".sp_obj_insert(
    v_rl_cls,
    jsonb_build_object(
      'Label', 'reid:' || v_study || ':' || v_code,
      'study_subject_id', v_ss_id,
      'vault_subject_id', v_vs.vault_subject_id,
      'study_code', v_study,
      'subject_code', v_code,
      'created_at_utc', to_char(v_now AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
    )
  );
  INSERT INTO portal."ScopedMetaObjects" ("ObjID", "ScopeID")
  VALUES (v_rl_obj_id, v_ctx.active_scope_id)
  ON CONFLICT DO NOTHING;

  INSERT INTO omics_vault.reidentification_link (
    scope_id, study_subject_id, vault_subject_id,
    study_code, subject_code, meta_obj_id, created_at_utc
  ) VALUES (
    v_ctx.active_scope_id, v_ss_id, v_vs.vault_subject_id,
    v_study, v_code, v_rl_obj_id, v_now
  )
  RETURNING omics_vault.reidentification_link.link_id INTO v_rl_id;

  RETURN QUERY SELECT v_ss_id, v_rl_id, v_ss_obj_id, v_study, v_code, v_now;
END;
$$;

-- ---------------------------------------------------------------------------
-- 8. omics/ReidentificationLink SQL class method: Reidentify (step-up + audit)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_vault.sp_reidentification_link_reidentify(
  p_session_token text,
  p_study_code text,
  p_subject_code text,
  p_justification text,
  p_break_glass_grant_id integer DEFAULT NULL
)
RETURNS TABLE (
  vault_subject_id integer,
  vault_subject_meta_obj_id integer,
  subject_ref text,
  study_code text,
  subject_code text,
  break_glass_grant_id integer,
  audit_id bigint,
  reidentified_at_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_vault, portal, "Meta", "RBAC", cfg, pg_temp
AS $$
#variable_conflict use_column
DECLARE
  v_ctx record;
  v_just text;
  v_bg_id integer;
  v_study text := upper(btrim(COALESCE(p_study_code, '')));
  v_code text := btrim(COALESCE(p_subject_code, ''));
  v_link record;
  v_now timestamptz := now();
  v_audit_id bigint;
BEGIN
  SELECT * INTO v_ctx FROM portal.fn_session_resolve(p_session_token) LIMIT 1;
  IF v_ctx.session_id IS NULL OR COALESCE(v_ctx.revoked, false) THEN
    PERFORM portal.fn_semantic_raise('GS401', 'session denied');
  END IF;
  IF v_ctx.active_scope_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS403', 'active scope required');
  END IF;

  -- Step-up authentication is mandatory (GS428 if missing/expired/MFA absent).
  PERFORM portal.sp_session_assert_method_step_up(
    p_session_token, 'omics/ReidentificationLink', 'Reidentify'
  );

  -- Non-empty, PHI-free justification is mandatory (GS400 otherwise).
  v_just := omics_vault.fn_validate_justification(p_justification);

  -- Optional break-glass grant validation (or active break-glass tagging).
  v_bg_id := omics_vault.fn_validate_break_glass_grant(
    v_ctx.user_id, v_ctx.active_scope_id, p_break_glass_grant_id
  );

  SELECT
    rl.link_id,
    rl.vault_subject_id,
    rl.study_code,
    rl.subject_code,
    vs.meta_obj_id AS vs_meta_obj_id,
    vs.subject_ref
  INTO v_link
  FROM omics_vault.reidentification_link rl
  JOIN omics_vault.vault_subject vs ON vs.vault_subject_id = rl.vault_subject_id
  WHERE rl.scope_id = v_ctx.active_scope_id
    AND rl.study_code = v_study
    AND rl.subject_code = v_code;

  IF NOT FOUND THEN
    PERFORM portal.fn_semantic_raise('GS404', 'reidentification_link not found in active scope');
  END IF;

  IF omics_vault.fn_vault_subject_is_shredded(v_link.vault_subject_id) THEN
    PERFORM portal.fn_semantic_raise(
      'GS409',
      'vault_subject_shredded: cannot re-identify a crypto-shredded subject'
    );
  END IF;

  INSERT INTO omics_vault.reidentification_audit_ledger (
    scope_id, actor_user_id, actor_session_id, action_kind,
    study_code, subject_code, object_uuid_key,
    justification, break_glass_grant_id, outcome, recorded_at_utc
  ) VALUES (
    v_ctx.active_scope_id, v_ctx.user_id, v_ctx.session_id, 'reidentify',
    v_link.study_code, v_link.subject_code, NULL,
    v_just, v_bg_id, 'allowed', v_now
  )
  RETURNING omics_vault.reidentification_audit_ledger.audit_id INTO v_audit_id;

  RETURN QUERY
    SELECT
      v_link.vault_subject_id,
      v_link.vs_meta_obj_id,
      v_link.subject_ref,
      v_link.study_code,
      v_link.subject_code,
      v_bg_id,
      v_audit_id,
      v_now;
END;
$$;

-- ---------------------------------------------------------------------------
-- 9. omics/FileNameLink SQL class methods: Register, Resolve (step-up + audit)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_vault.sp_file_name_link_register(
  p_session_token text,
  p_study_code text,
  p_subject_code text,
  p_object_uuid_key text,
  p_original_filename_envelope jsonb DEFAULT NULL,
  p_existing_meta_obj_id integer DEFAULT NULL
)
RETURNS TABLE (
  file_name_link_id integer,
  meta_obj_id integer,
  study_code text,
  subject_code text,
  object_uuid_key text,
  created_at_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_vault, portal, "Meta", "RBAC", cfg, pg_temp
AS $$
#variable_conflict use_column
DECLARE
  v_ctx record;
  v_study text := upper(btrim(COALESCE(p_study_code, '')));
  v_code text := btrim(COALESCE(p_subject_code, ''));
  v_key text := btrim(COALESCE(p_object_uuid_key, ''));
  v_code_rule text;
  v_cls_id integer;
  v_obj_id integer;
  v_link_id integer;
  v_now timestamptz := now();
  v_vs_id integer;
BEGIN
  SELECT * INTO v_ctx FROM portal.fn_session_resolve(p_session_token) LIMIT 1;
  IF v_ctx.session_id IS NULL OR COALESCE(v_ctx.revoked, false) THEN
    PERFORM portal.fn_semantic_raise('GS401', 'session denied');
  END IF;
  IF v_ctx.active_scope_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS403', 'active scope required');
  END IF;

  IF v_study = '' OR v_study !~ '^[A-Z0-9_-]{2,64}$' THEN
    PERFORM portal.fn_semantic_raise('GS400', 'study_code must match ^[A-Z0-9_-]{2,64}$');
  END IF;

  v_code_rule := omics_vault.fn_check_study_subject_code(v_code);
  IF v_code_rule IS NOT NULL THEN
    PERFORM portal.fn_semantic_raise('GS400', format('subject_code_rejected:%s', v_code_rule));
  END IF;

  -- Require an opaque UUID v4 somewhere in object_uuid_key and forbid traversal/whitespace.
  IF v_key = '' OR v_key ~ '\s' OR v_key LIKE '%..%'
     OR v_key !~* '[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}' THEN
    PERFORM portal.fn_semantic_raise('GS400', 'object_uuid_key must contain a valid UUID v4 without whitespace or traversal');
  END IF;

  SELECT ss.vault_subject_id
  INTO v_vs_id
  FROM omics_vault.study_subject ss
  WHERE ss.scope_id = v_ctx.active_scope_id
    AND ss.study_code = v_study
    AND ss.subject_code = v_code;

  IF v_vs_id IS NOT NULL AND omics_vault.fn_vault_subject_is_shredded(v_vs_id) THEN
    PERFORM portal.fn_semantic_raise('GS409', 'vault_subject_shredded: cannot register filename link for shredded subject');
  END IF;

  SELECT c."ID" INTO v_cls_id FROM "Meta"."Classes" c WHERE c."Name" = 'omics/FileNameLink' LIMIT 1;
  IF v_cls_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS404', 'omics/FileNameLink Meta class not registered');
  END IF;

  PERFORM set_config('goliath.actor_user_id', v_ctx.user_id::text, true);
  PERFORM set_config('goliath.actor_session_id', v_ctx.session_id::text, true);

  IF p_existing_meta_obj_id IS NOT NULL THEN
    IF NOT EXISTS (
      SELECT 1 FROM "Meta"."Objs" o WHERE o."ID" = p_existing_meta_obj_id AND o."ClassID" = v_cls_id
    ) THEN
      PERFORM portal.fn_semantic_raise('GS404', 'existing_meta_obj_id is not an omics/FileNameLink');
    END IF;
    v_obj_id := p_existing_meta_obj_id;
  ELSE
    -- Label is the opaque UUID key, NEVER the original filename.
    -- original_filename is Sensitivity='restricted' (GoliathApp trigger rejects plaintext).
    v_obj_id := "Meta".sp_obj_insert(
      v_cls_id,
      jsonb_build_object(
        'Label', v_key,
        'original_filename', p_original_filename_envelope,
        'object_uuid_key', v_key,
        'study_code', v_study,
        'subject_code', v_code,
        'created_at_utc', to_char(v_now AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
      )
    );
  END IF;

  INSERT INTO portal."ScopedMetaObjects" ("ObjID", "ScopeID")
  VALUES (v_obj_id, v_ctx.active_scope_id)
  ON CONFLICT DO NOTHING;

  INSERT INTO omics_vault.file_name_link (
    scope_id, study_code, subject_code, object_uuid_key,
    meta_obj_id, created_by_user_id, created_at_utc
  ) VALUES (
    v_ctx.active_scope_id, v_study, v_code, v_key,
    v_obj_id, v_ctx.user_id, v_now
  )
  RETURNING omics_vault.file_name_link.file_name_link_id INTO v_link_id;

  RETURN QUERY SELECT v_link_id, v_obj_id, v_study, v_code, v_key, v_now;
END;
$$;

CREATE OR REPLACE FUNCTION omics_vault.sp_file_name_link_resolve(
  p_session_token text,
  p_study_code text,
  p_object_uuid_key text,
  p_justification text,
  p_break_glass_grant_id integer DEFAULT NULL
)
RETURNS TABLE (
  file_name_link_id integer,
  meta_obj_id integer,
  study_code text,
  subject_code text,
  object_uuid_key text,
  break_glass_grant_id integer,
  audit_id bigint,
  resolved_at_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_vault, portal, "Meta", "RBAC", cfg, pg_temp
AS $$
#variable_conflict use_column
DECLARE
  v_ctx record;
  v_just text;
  v_bg_id integer;
  v_study text := upper(btrim(COALESCE(p_study_code, '')));
  v_key text := btrim(COALESCE(p_object_uuid_key, ''));
  v_fn omics_vault.file_name_link%ROWTYPE;
  v_vs_id integer;
  v_now timestamptz := now();
  v_audit_id bigint;
BEGIN
  SELECT * INTO v_ctx FROM portal.fn_session_resolve(p_session_token) LIMIT 1;
  IF v_ctx.session_id IS NULL OR COALESCE(v_ctx.revoked, false) THEN
    PERFORM portal.fn_semantic_raise('GS401', 'session denied');
  END IF;
  IF v_ctx.active_scope_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS403', 'active scope required');
  END IF;

  -- Step-up authentication is mandatory (GS428 if missing/expired/MFA absent).
  PERFORM portal.sp_session_assert_method_step_up(
    p_session_token, 'omics/FileNameLink', 'Resolve'
  );

  v_just := omics_vault.fn_validate_justification(p_justification);
  v_bg_id := omics_vault.fn_validate_break_glass_grant(
    v_ctx.user_id, v_ctx.active_scope_id, p_break_glass_grant_id
  );

  SELECT * INTO v_fn
  FROM omics_vault.file_name_link fn
  WHERE fn.scope_id = v_ctx.active_scope_id
    AND fn.study_code = v_study
    AND fn.object_uuid_key = v_key;

  IF NOT FOUND THEN
    PERFORM portal.fn_semantic_raise('GS404', 'file_name_link not found in active scope');
  END IF;

  SELECT ss.vault_subject_id
  INTO v_vs_id
  FROM omics_vault.study_subject ss
  WHERE ss.scope_id = v_ctx.active_scope_id
    AND ss.study_code = v_fn.study_code
    AND ss.subject_code = v_fn.subject_code;

  IF v_vs_id IS NOT NULL AND omics_vault.fn_vault_subject_is_shredded(v_vs_id) THEN
    PERFORM portal.fn_semantic_raise(
      'GS409',
      'vault_subject_shredded: cannot resolve filename link for a crypto-shredded subject'
    );
  END IF;

  INSERT INTO omics_vault.reidentification_audit_ledger (
    scope_id, actor_user_id, actor_session_id, action_kind,
    study_code, subject_code, object_uuid_key,
    justification, break_glass_grant_id, outcome, recorded_at_utc
  ) VALUES (
    v_ctx.active_scope_id, v_ctx.user_id, v_ctx.session_id, 'file_name_resolve',
    v_fn.study_code, v_fn.subject_code, v_fn.object_uuid_key,
    v_just, v_bg_id, 'allowed', v_now
  )
  RETURNING omics_vault.reidentification_audit_ledger.audit_id INTO v_audit_id;

  RETURN QUERY
    SELECT
      v_fn.file_name_link_id,
      v_fn.meta_obj_id,
      v_fn.study_code,
      v_fn.subject_code,
      v_fn.object_uuid_key,
      v_bg_id,
      v_audit_id,
      v_now;
END;
$$;
