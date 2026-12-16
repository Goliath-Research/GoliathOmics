-- =============================================================================
-- 38_omics_storage_endpoint_hardening.sql
--
-- PR-E: QNAP / S3-compatible object-storage endpoint hardening & key-provider
-- binding on the existing omics/StorageLocation Meta class (no new platform/*
-- classes; HIPAA-aligned safeguards):
--   * Adds addressing_style ('path' | 'virtual'), data_classification
--     ('phi' | 'deidentified' | 'non_phi'), require_client_side_encryption,
--     key_provider_ref, credential_env_prefix (env-var name prefix ONLY,
--     never secret values), ca_bundle_env_var, and study_prefix_template to
--     omics_clinical.storage_location and omics/StorageLocation Meta fields.
--   * Enforces fail-closed DB invariants:
--       - data_classification = 'phi' requires require_client_side_encryption = true
--         AND a non-empty key_provider_ref.
--       - s3_compatible endpoints MUST use https:// (TLS-only).
--       - credential_env_prefix / ca_bundle_env_var MUST be valid uppercase env-var
--         identifiers (never literal keys or secrets).
--   * Adds omics_clinical.sp_storage_location_configure_hardening(...) to update
--     and mirror hardening metadata into Meta.ObjValues cleanly.
--
-- Safe to re-run (idempotent).
-- =============================================================================

ALTER TABLE omics_clinical.storage_location
  ADD COLUMN IF NOT EXISTS addressing_style text NOT NULL DEFAULT 'path',
  ADD COLUMN IF NOT EXISTS data_classification text NOT NULL DEFAULT 'non_phi',
  ADD COLUMN IF NOT EXISTS require_client_side_encryption boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS key_provider_ref text NULL,
  ADD COLUMN IF NOT EXISTS credential_env_prefix text NULL,
  ADD COLUMN IF NOT EXISTS ca_bundle_env_var text NULL,
  ADD COLUMN IF NOT EXISTS study_prefix_template text NOT NULL DEFAULT '{study_code}/';

DO $storage_location_hardening_constraints$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'chk_storage_location_addressing_style'
  ) THEN
    ALTER TABLE omics_clinical.storage_location
      ADD CONSTRAINT chk_storage_location_addressing_style
      CHECK (addressing_style IN ('path', 'virtual'));
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'chk_storage_location_data_classification'
  ) THEN
    ALTER TABLE omics_clinical.storage_location
      ADD CONSTRAINT chk_storage_location_data_classification
      CHECK (data_classification IN ('phi', 'deidentified', 'non_phi'));
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'chk_storage_location_phi_requires_encryption'
  ) THEN
    ALTER TABLE omics_clinical.storage_location
      ADD CONSTRAINT chk_storage_location_phi_requires_encryption
      CHECK (
        data_classification <> 'phi'
        OR (
          require_client_side_encryption = true
          AND key_provider_ref IS NOT NULL
          AND btrim(key_provider_ref) <> ''
        )
      );
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'chk_storage_location_env_prefix_name'
  ) THEN
    ALTER TABLE omics_clinical.storage_location
      ADD CONSTRAINT chk_storage_location_env_prefix_name
      CHECK (
        credential_env_prefix IS NULL
        OR credential_env_prefix ~ '^[A-Z][A-Z0-9_]{1,63}$'
      );
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'chk_storage_location_ca_env_var_name'
  ) THEN
    ALTER TABLE omics_clinical.storage_location
      ADD CONSTRAINT chk_storage_location_ca_env_var_name
      CHECK (
        ca_bundle_env_var IS NULL
        OR ca_bundle_env_var ~ '^[A-Z][A-Z0-9_]{1,63}$'
      );
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'chk_storage_location_s3_https_only'
  ) THEN
    ALTER TABLE omics_clinical.storage_location
      ADD CONSTRAINT chk_storage_location_s3_https_only
      CHECK (
        kind <> 's3_compatible'
        OR endpoint IS NULL
        OR endpoint ~* '^https://'
      );
  END IF;
END
$storage_location_hardening_constraints$;

DO $register_storage_location_hardening_fields$
DECLARE
  v_loc_cls integer;
BEGIN
  SELECT c."ID" INTO v_loc_cls
  FROM "Meta"."Classes" c
  WHERE c."Name" = 'omics/StorageLocation'
  LIMIT 1;

  IF v_loc_cls IS NOT NULL THEN
    PERFORM set_config('goliath.meta_defer_view_refresh', 'on', true);

    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'addressing_style', 'omics/meta/s3_addressing_style', 'string',
      '{"type": "string", "enum": ["path", "virtual"]}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'data_classification', 'omics/meta/storage_data_classification', 'string',
      '{"type": "string", "enum": ["phi", "deidentified", "non_phi"]}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'require_client_side_encryption', 'omics/meta/bool', 'bool',
      '{"type": "boolean"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'key_provider_ref', 'omics/meta/key_provider_ref', 'string',
      '{"type": ["string", "null"], "maxLength": 128}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'credential_env_prefix', 'omics/meta/env_var_name_nullable', 'string',
      '{"type": ["string", "null"], "maxLength": 64, "pattern": "^[A-Z][A-Z0-9_]{1,63}$"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'ca_bundle_env_var', 'omics/meta/env_var_name_nullable', 'string',
      '{"type": ["string", "null"], "maxLength": 64, "pattern": "^[A-Z][A-Z0-9_]{1,63}$"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'study_prefix_template', 'omics/meta/study_prefix_template', 'string',
      '{"type": "string", "maxLength": 128}'::jsonb, false
    );

    PERFORM set_config('goliath.meta_defer_view_refresh', 'off', true);
    IF to_regprocedure('"Meta".sp_class_refresh_view(integer)') IS NOT NULL THEN
      PERFORM "Meta".sp_class_refresh_view(v_loc_cls);
    END IF;
  END IF;
END
$register_storage_location_hardening_fields$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_storage_location_configure_hardening(
  p_location_id integer,
  p_addressing_style text DEFAULT 'path',
  p_data_classification text DEFAULT 'phi',
  p_require_client_side_encryption boolean DEFAULT true,
  p_key_provider_ref text DEFAULT NULL,
  p_credential_env_prefix text DEFAULT NULL,
  p_ca_bundle_env_var text DEFAULT NULL,
  p_study_prefix_template text DEFAULT '{study_code}/'
)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_style text := lower(btrim(COALESCE(p_addressing_style, 'path')));
  v_class text := lower(btrim(COALESCE(p_data_classification, 'phi')));
  v_key_ref text := NULLIF(btrim(COALESCE(p_key_provider_ref, '')), '');
  v_env_prefix text := NULLIF(btrim(COALESCE(p_credential_env_prefix, '')), '');
  v_ca_env text := NULLIF(btrim(COALESCE(p_ca_bundle_env_var, '')), '');
  v_tpl text := COALESCE(NULLIF(btrim(COALESCE(p_study_prefix_template, '')), ''), '{study_code}/');
  v_loc record;
  v_cls integer;
BEGIN
  IF v_class = 'phi' AND (NOT COALESCE(p_require_client_side_encryption, false) OR v_key_ref IS NULL) THEN
    RAISE EXCEPTION 'phi_endpoint_requires_encryption_and_key_provider: PHI storage endpoints must enable client-side encryption and bind key_provider_ref'
      USING ERRCODE = '23514';
  END IF;

  UPDATE omics_clinical.storage_location
  SET addressing_style = v_style,
      data_classification = v_class,
      require_client_side_encryption = COALESCE(p_require_client_side_encryption, false),
      key_provider_ref = v_key_ref,
      credential_env_prefix = v_env_prefix,
      ca_bundle_env_var = v_ca_env,
      study_prefix_template = v_tpl
  WHERE id = p_location_id
  RETURNING id, meta_obj_id INTO v_loc;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'storage_location_not_found: id=%', p_location_id
      USING ERRCODE = 'P0002';
  END IF;

  IF v_loc.meta_obj_id IS NOT NULL THEN
    SELECT c."ID" INTO v_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StorageLocation' LIMIT 1;
    IF v_cls IS NOT NULL THEN
      UPDATE "Meta"."ObjValues"
      SET "Data" = COALESCE("Data", '{}'::jsonb) || jsonb_build_object(
        'addressing_style', v_style,
        'data_classification', v_class,
        'require_client_side_encryption', COALESCE(p_require_client_side_encryption, false),
        'key_provider_ref', v_key_ref,
        'credential_env_prefix', v_env_prefix,
        'ca_bundle_env_var', v_ca_env,
        'study_prefix_template', v_tpl
      )
      WHERE "ObjID" = v_loc.meta_obj_id AND "ClassID" = v_cls;
    END IF;
  END IF;

  RETURN v_loc.id;
END;
$$;
