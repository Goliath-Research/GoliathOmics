-- 32_omics_storage_monitoring_and_retention.sql
--
-- HIPAA Phase E-2 (External Storage Workstream):
--   * S6: Provider access logging and ingestion (omics/ProviderLogSource, append-only
--         M8 ledger omics_clinical.provider_access_log with exact-once deduplication,
--         delivery-gap incident alerting via portal.sp_session_incident_open, and
--         partner read-only coded log view for LogSharingRequired DUAs).
--   * S7: Reconciliation (omics/StorageReconciliation with Run and Escalate methods
--         matching provider access logs against portal.storage_access_audit and S3
--         short-lived grants; unmatched access, post-expiry access, and missing log
--         windows open a platform/SecurityIncident with attached storage-audit
--         evidence via portal.sp_session_incident_attach_evidence).
--   * S8: Stores that cannot log every access (non_logging_policy on
--         omics/StorageLocation: provider_logged, no_study_data, ciphertext_only,
--         container_disk_ephemeral; DB trigger & method enforcement refusing study
--         objects on no_study_data/container_disk_ephemeral and refusing plaintext
--         on ciphertext_only; per-location logging status reported by S7).
--   * S9: Tier-2 content scan (omics/StoredObject.ScanMetadata and
--         omics/ResultsIntake.Rescan checking object keys, provider metadata,
--         manifests, log files, results rows, and portal.storage_access_audit keys
--         against code/key formats, Safe Harbor constraints, and PHI deny-patterns;
--         any hit opens a platform/SecurityIncident without echoing raw PHI).
--   * S10: Retention and deletion (omics/StorageRetentionPolicy with PurgeExpired and
--          ShredSubject; respects LegalHold and object locks with deferred-deletion
--          tracking; ShredSubject calls portal.sp_session_shred_subject to destroy
--          S4 data keys and deletes objects with storage-audit delete entries
--          reconcilable against provider logs).
--
-- All timestamps are UTC timestamptz (*_at_utc / *_until_utc / *_start_utc / *_end_utc).
-- Idempotent: safe to re-run after files 01-31.

SET client_min_messages = warning;

CREATE SCHEMA IF NOT EXISTS omics_clinical;

-- ---------------------------------------------------------------------------
-- 1. S8: Non-logging store policy on omics/StorageLocation & enforcement
-- ---------------------------------------------------------------------------
ALTER TABLE omics_clinical.storage_location
  ADD COLUMN IF NOT EXISTS non_logging_policy varchar(32) NOT NULL DEFAULT 'no_study_data';

ALTER TABLE omics_clinical.storage_location
  ADD COLUMN IF NOT EXISTS non_logging_policy_notes text NULL;

DO $storage_location_s8_constraints$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'ck_storage_location_non_logging_policy'
  ) THEN
    ALTER TABLE omics_clinical.storage_location
      ADD CONSTRAINT ck_storage_location_non_logging_policy
      CHECK (non_logging_policy IN (
        'provider_logged',
        'no_study_data',
        'ciphertext_only',
        'container_disk_ephemeral'
      ));
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'ck_storage_location_non_logging_policy_notes_len'
  ) THEN
    ALTER TABLE omics_clinical.storage_location
      ADD CONSTRAINT ck_storage_location_non_logging_policy_notes_len
      CHECK (non_logging_policy_notes IS NULL OR length(non_logging_policy_notes) <= 1000);
  END IF;
END
$storage_location_s8_constraints$;

-- Normalize any pre-existing Phase E-1 rows before enabling the consistency guard.
UPDATE omics_clinical.storage_location
SET non_logging_policy = CASE
      WHEN supports_access_logs THEN 'provider_logged'
      WHEN kind = 'container_disk' THEN 'container_disk_ephemeral'
      WHEN kind = 'network_volume' THEN 'no_study_data'
      ELSE 'ciphertext_only'
    END
WHERE (supports_access_logs AND non_logging_policy <> 'provider_logged')
   OR (NOT supports_access_logs AND non_logging_policy = 'provider_logged');

CREATE OR REPLACE FUNCTION omics_clinical.fn_storage_location_s8_policy_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = omics_clinical, pg_catalog, pg_temp
AS $$
BEGIN
  IF NEW.supports_access_logs AND NEW.non_logging_policy <> 'provider_logged' THEN
    RAISE EXCEPTION
      'non_logging_policy_conflicts_with_access_logs: location % supports_access_logs=true requires non_logging_policy=provider_logged (got %)',
      NEW.location_code, NEW.non_logging_policy
      USING ERRCODE = '23514';
  END IF;

  IF NOT NEW.supports_access_logs AND NEW.non_logging_policy = 'provider_logged' THEN
    RAISE EXCEPTION
      'unlogged_location_requires_s8_policy: location % supports_access_logs=false cannot use non_logging_policy=provider_logged',
      NEW.location_code
      USING ERRCODE = '23514';
  END IF;

  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_storage_location_s8_policy_guard ON omics_clinical.storage_location;
CREATE TRIGGER trg_storage_location_s8_policy_guard
  BEFORE INSERT OR UPDATE ON omics_clinical.storage_location
  FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_storage_location_s8_policy_guard();

-- S8 enforcement on omics_clinical.stored_object (trigger prevents direct-SQL bypass).
CREATE OR REPLACE FUNCTION omics_clinical.fn_stored_object_s8_policy_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = omics_clinical, pg_catalog, pg_temp
AS $$
DECLARE
  v_loc record;
BEGIN
  IF NEW.status = 'DELETED' THEN
    RETURN NEW;
  END IF;

  SELECT l.location_code, l.non_logging_policy
  INTO v_loc
  FROM omics_clinical.storage_location l
  WHERE l.id = NEW.location_id;

  IF NOT FOUND THEN
    RETURN NEW;
  END IF;

  IF v_loc.non_logging_policy = 'no_study_data' THEN
    RAISE EXCEPTION
      'storage_location_forbids_study_data: location % has S8 policy no_study_data and rejects study StoredObject rows',
      v_loc.location_code
      USING ERRCODE = '23514';
  END IF;

  IF v_loc.non_logging_policy = 'container_disk_ephemeral' THEN
    RAISE EXCEPTION
      'storage_location_ephemeral_scratch_only: location % has S8 policy container_disk_ephemeral and rejects persistent StoredObject rows',
      v_loc.location_code
      USING ERRCODE = '23514';
  END IF;

  IF v_loc.non_logging_policy = 'ciphertext_only'
     AND (NEW.ciphertext_sha256 IS NULL OR NEW.data_key_id IS NULL) THEN
    RAISE EXCEPTION
      'ciphertext_only_location_requires_s4_encryption: location % has S8 policy ciphertext_only and requires both ciphertext_sha256 and data_key_id',
      v_loc.location_code
      USING ERRCODE = '23514';
  END IF;

  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_stored_object_s8_policy_guard ON omics_clinical.stored_object;
CREATE TRIGGER trg_stored_object_s8_policy_guard
  BEFORE INSERT OR UPDATE ON omics_clinical.stored_object
  FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_stored_object_s8_policy_guard();

-- Replace 16-arg sp_storage_location_upsert with backward-compatible 18-arg version supporting S8 fields.
DROP FUNCTION IF EXISTS omics_clinical.sp_storage_location_upsert(
  text, text, integer, text, smallint, text, text, text, bigint, text, text,
  boolean, boolean, boolean, timestamptz, text
);

CREATE OR REPLACE FUNCTION omics_clinical.sp_storage_location_upsert(
  p_location_code text,
  p_display_name text,
  p_vendor_id integer,
  p_kind text,
  p_tier smallint,
  p_endpoint text DEFAULT NULL,
  p_bucket_or_share text DEFAULT NULL,
  p_region text DEFAULT NULL,
  p_credential_id bigint DEFAULT NULL,
  p_credential_name text DEFAULT NULL,
  p_storage_endpoint_name text DEFAULT NULL,
  p_supports_access_logs boolean DEFAULT false,
  p_supports_object_lock boolean DEFAULT false,
  p_supports_scoped_credentials boolean DEFAULT false,
  p_verified_at_utc timestamptz DEFAULT NULL,
  p_status text DEFAULT 'ACTIVE',
  p_non_logging_policy text DEFAULT NULL,
  p_non_logging_policy_notes text DEFAULT NULL
)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, cfg, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_code text := lower(btrim(COALESCE(p_location_code, '')));
  v_name text := btrim(COALESCE(p_display_name, ''));
  v_kind text := lower(btrim(COALESCE(p_kind, '')));
  v_status text := upper(btrim(COALESCE(p_status, 'ACTIVE')));
  v_endpoint text := NULLIF(btrim(COALESCE(p_endpoint, '')), '');
  v_bucket text := NULLIF(btrim(COALESCE(p_bucket_or_share, '')), '');
  v_region text := NULLIF(btrim(COALESCE(p_region, '')), '');
  v_cred_name text := NULLIF(btrim(COALESCE(p_credential_name, '')), '');
  v_ep_name text := NULLIF(btrim(COALESCE(p_storage_endpoint_name, '')), '');
  v_logs boolean := COALESCE(p_supports_access_logs, false);
  v_policy text := NULLIF(lower(btrim(COALESCE(p_non_logging_policy, ''))), '');
  v_policy_notes text := NULLIF(btrim(COALESCE(p_non_logging_policy_notes, '')), '');
  v_baa_status text;
  v_id integer;
  v_meta_obj_id integer;
  v_cls integer;
  v_doc jsonb;
BEGIN
  IF v_policy IS NULL THEN
    v_policy := CASE
      WHEN v_logs THEN 'provider_logged'
      WHEN v_kind = 'container_disk' THEN 'container_disk_ephemeral'
      WHEN v_kind = 'network_volume' THEN 'no_study_data'
      ELSE 'ciphertext_only'
    END;
  END IF;

  IF p_tier = 1 AND v_status <> 'RETIRED' THEN
    SELECT v.baa_status INTO v_baa_status
    FROM omics_clinical.storage_vendor v
    WHERE v.id = p_vendor_id;

    IF v_baa_status IS DISTINCT FROM 'signed' THEN
      RAISE EXCEPTION
        'tier1_storage_location_requires_signed_baa: location % cannot be saved as Tier 1 because vendor_id=% has baa_status=%',
        v_code, p_vendor_id, COALESCE(v_baa_status, 'missing')
        USING ERRCODE = '23514';
    END IF;
  END IF;

  INSERT INTO omics_clinical.storage_location (
    location_code, display_name, vendor_id, kind, tier, endpoint,
    bucket_or_share, region, credential_id, credential_name, storage_endpoint_name,
    supports_access_logs, supports_object_lock, supports_scoped_credentials,
    verified_at_utc, status, non_logging_policy, non_logging_policy_notes, updated_at_utc
  ) VALUES (
    v_code, v_name, p_vendor_id, v_kind, p_tier, v_endpoint,
    v_bucket, v_region, p_credential_id, v_cred_name, v_ep_name,
    v_logs,
    COALESCE(p_supports_object_lock, false),
    COALESCE(p_supports_scoped_credentials, false),
    p_verified_at_utc, v_status, v_policy, v_policy_notes, now()
  )
  ON CONFLICT (location_code) DO UPDATE SET
    display_name = EXCLUDED.display_name,
    vendor_id = EXCLUDED.vendor_id,
    kind = EXCLUDED.kind,
    tier = EXCLUDED.tier,
    endpoint = EXCLUDED.endpoint,
    bucket_or_share = EXCLUDED.bucket_or_share,
    region = EXCLUDED.region,
    credential_id = EXCLUDED.credential_id,
    credential_name = EXCLUDED.credential_name,
    storage_endpoint_name = EXCLUDED.storage_endpoint_name,
    supports_access_logs = EXCLUDED.supports_access_logs,
    supports_object_lock = EXCLUDED.supports_object_lock,
    supports_scoped_credentials = EXCLUDED.supports_scoped_credentials,
    verified_at_utc = EXCLUDED.verified_at_utc,
    status = EXCLUDED.status,
    non_logging_policy = EXCLUDED.non_logging_policy,
    non_logging_policy_notes = EXCLUDED.non_logging_policy_notes,
    updated_at_utc = now()
  RETURNING id, meta_obj_id INTO v_id, v_meta_obj_id;

  SELECT c."ID" INTO v_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StorageLocation' LIMIT 1;
  IF v_cls IS NOT NULL THEN
    v_doc := jsonb_build_object(
      'location_code', v_code,
      'display_name', v_name,
      'vendor_id', p_vendor_id,
      'kind', v_kind,
      'tier', p_tier,
      'endpoint', v_endpoint,
      'bucket_or_share', v_bucket,
      'region', v_region,
      'credential_id', p_credential_id,
      'credential_name', v_cred_name,
      'storage_endpoint_name', v_ep_name,
      'supports_access_logs', v_logs,
      'supports_object_lock', COALESCE(p_supports_object_lock, false),
      'supports_scoped_credentials', COALESCE(p_supports_scoped_credentials, false),
      'verified_at_utc', CASE WHEN p_verified_at_utc IS NULL THEN NULL ELSE to_char(p_verified_at_utc, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') END,
      'status', v_status,
      'non_logging_policy', v_policy,
      'non_logging_policy_notes', v_policy_notes
    );
    IF v_meta_obj_id IS NULL THEN
      v_meta_obj_id := "Meta".sp_obj_insert(v_cls, v_doc);
      UPDATE omics_clinical.storage_location SET meta_obj_id = v_meta_obj_id WHERE id = v_id;
    ELSE
      PERFORM "Meta".sp_obj_update(v_meta_obj_id, v_doc);
    END IF;
  END IF;

  RETURN v_id;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_storage_location_set_non_logging_policy(
  p_location_id integer,
  p_non_logging_policy text,
  p_non_logging_policy_notes text DEFAULT NULL
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_loc record;
  v_policy text := lower(btrim(COALESCE(p_non_logging_policy, '')));
  v_notes text := NULLIF(btrim(COALESCE(p_non_logging_policy_notes, '')), '');
BEGIN
  SELECT * INTO v_loc
  FROM omics_clinical.storage_location l
  WHERE l.id = p_location_id
  FOR UPDATE;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'storage_location_not_found: id=%', p_location_id
      USING ERRCODE = 'P0002';
  END IF;

  UPDATE omics_clinical.storage_location
  SET non_logging_policy = v_policy,
      non_logging_policy_notes = v_notes,
      updated_at_utc = now()
  WHERE id = p_location_id;

  IF v_loc.meta_obj_id IS NOT NULL THEN
    PERFORM "Meta".sp_obj_update(
      v_loc.meta_obj_id,
      "Meta".fn_merged_obj_document(v_loc.meta_obj_id) || jsonb_build_object(
        'non_logging_policy', v_policy,
        'non_logging_policy_notes', v_notes
      )
    );
  END IF;
END;
$$;

-- ---------------------------------------------------------------------------
-- 2. Register Meta classes, fields & methods for S6, S7, S8, S9, S10
-- ---------------------------------------------------------------------------
DO $register_phase_e2_classes$
DECLARE
  v_parent_entity integer;
  v_loc_cls integer;
  v_obj_cls integer;
  v_intake_cls integer;
  v_log_src_cls integer;
  v_recon_cls integer;
  v_ret_cls integer;
BEGIN
  PERFORM set_config('goliath.meta_defer_view_refresh', 'on', true);
  SELECT c."ID" INTO v_parent_entity FROM "Meta"."Classes" c WHERE c."Name" = 'platform/Entity' LIMIT 1;

  IF v_parent_entity IS NOT NULL THEN
    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/ProviderLogSource', v_parent_entity, 'OmicsProviderLogSource'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ProviderLogSource');

    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/StorageReconciliation', v_parent_entity, 'OmicsStorageReconciliation'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StorageReconciliation');

    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/StorageRetentionPolicy', v_parent_entity, 'OmicsStorageRetentionPolicy'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StorageRetentionPolicy');
  END IF;

  -- S8 additions on omics/StorageLocation
  SELECT c."ID" INTO v_loc_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StorageLocation' LIMIT 1;
  IF v_loc_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'non_logging_policy', 'omics/meta/non_logging_policy', 'string',
      '{"type": "string", "enum": ["provider_logged", "no_study_data", "ciphertext_only", "container_disk_ephemeral"]}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'non_logging_policy_notes', 'omics/meta/non_logging_policy_notes', 'string',
      '{"type": ["string", "null"], "maxLength": 1000}'::jsonb, false
    );

    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    SELECT
      v_loc_cls,
      'SetNonLoggingPolicy',
      'Record the S8 non-logging store policy (provider_logged, no_study_data, ciphertext_only, container_disk_ephemeral) on an omics/StorageLocation',
      'sql',
      'omics_clinical.sp_storage_location_set_non_logging_policy',
      false
    WHERE NOT EXISTS (
      SELECT 1 FROM "Meta"."Methods" m WHERE m."ClassID" = v_loc_cls AND m."Name" = 'SetNonLoggingPolicy'
    );
  END IF;

  -- S6: omics/ProviderLogSource
  SELECT c."ID" INTO v_log_src_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ProviderLogSource' LIMIT 1;
  IF v_log_src_cls IS NOT NULL THEN
    UPDATE "Meta"."Classes" SET "AuditReads" = true WHERE "ID" = v_log_src_cls;

    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_log_src_cls, 'source_code', 'omics/meta/provider_log_source_code', 'string',
      '{"type": "string", "pattern": "^[a-z0-9][a-z0-9._-]{1,63}$"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_log_src_cls, 'location_id', 'omics/ref/storage_location', 'int',
      '{"type": "integer", "x-goliath-relation": {"entity": "omics.storage_location", "class": "omics/StorageLocation", "key": "id"}}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_log_src_cls, 'kind', 'omics/meta/provider_log_source_kind', 'string',
      '{"type": "string", "enum": ["s3_server_access_log", "b2_access_log", "azure_storage_log", "partner_dua_log_view", "qnap_access_log"]}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_log_src_cls, 'log_destination_uri', 'omics/meta/log_destination_uri', 'string',
      '{"type": ["string", "null"], "maxLength": 512}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_log_src_cls, 'expected_delay_minutes', 'omics/meta/expected_delay_minutes', 'int',
      '{"type": "integer", "minimum": 1, "maximum": 10080}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_log_src_cls, 'last_ingested_at_utc', 'omics/meta/datetime_nullable', 'datetime',
      '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_log_src_cls, 'log_sharing_required', 'omics/meta/bool', 'bool',
      '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_log_src_cls, 'dua_id', 'omics/ref/data_use_agreement', 'int',
      '{"type": ["integer", "null"], "x-goliath-relation": {"class": "omics/DataUseAgreement", "key": "id"}}'::jsonb,
      false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_log_src_cls, 'status', 'omics/meta/provider_log_source_status', 'string',
      '{"type": "string", "enum": ["ACTIVE", "DISABLED", "ALERTING"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_log_src_cls, 'last_gap_incident_obj_id', 'omics/meta/int_nullable', 'int',
      '{"type": ["integer", "null"]}'::jsonb, false
    );

    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    SELECT v_log_src_cls, m.name, m.descr, 'sql', m.impl_ref, false
    FROM (VALUES
      ('Upsert', 'Create or update an omics/ProviderLogSource bound to a provider-logged StorageLocation (and partner DUA when LogSharingRequired)', 'omics_clinical.sp_provider_log_source_upsert'),
      ('Ingest', 'Deduplicated exact-once ingestion of provider access log entries into the append-only provider-access ledger (no object content)', 'omics_clinical.sp_provider_log_ingest'),
      ('CheckDeliveryGap', 'Detect log delivery gaps exceeding ExpectedDelayMinutes and open a platform/SecurityIncident via portal.sp_session_incident_open', 'omics_clinical.sp_provider_log_check_delivery_gap')
    ) AS m(name, descr, impl_ref)
    WHERE NOT EXISTS (
      SELECT 1 FROM "Meta"."Methods" ex WHERE ex."ClassID" = v_log_src_cls AND ex."Name" = m.name
    );
  END IF;

  -- S7: omics/StorageReconciliation
  SELECT c."ID" INTO v_recon_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StorageReconciliation' LIMIT 1;
  IF v_recon_cls IS NOT NULL THEN
    UPDATE "Meta"."Classes" SET "AuditReads" = true WHERE "ID" = v_recon_cls;

    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_recon_cls, 'window_start_utc', 'omics/meta/datetime', 'datetime',
      '{"type": "string", "format": "date-time"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_recon_cls, 'window_end_utc', 'omics/meta/datetime', 'datetime',
      '{"type": "string", "format": "date-time"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_recon_cls, 'matched_count', 'omics/meta/int_nonneg', 'int',
      '{"type": "integer", "minimum": 0}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_recon_cls, 'unmatched_provider_count', 'omics/meta/int_nonneg', 'int',
      '{"type": "integer", "minimum": 0}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_recon_cls, 'expired_grant_access_count', 'omics/meta/int_nonneg', 'int',
      '{"type": "integer", "minimum": 0}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_recon_cls, 'missing_log_window_count', 'omics/meta/int_nonneg', 'int',
      '{"type": "integer", "minimum": 0}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_recon_cls, 'unused_grant_count', 'omics/meta/int_nonneg', 'int',
      '{"type": "integer", "minimum": 0}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_recon_cls, 'logged_location_count', 'omics/meta/int_nonneg', 'int',
      '{"type": "integer", "minimum": 0}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_recon_cls, 'unlogged_location_count', 'omics/meta/int_nonneg', 'int',
      '{"type": "integer", "minimum": 0}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_recon_cls, 'status', 'omics/meta/storage_reconciliation_status', 'string',
      '{"type": "string", "enum": ["CLEAN", "FINDINGS_DETECTED", "ESCALATED"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_recon_cls, 'incident_obj_id', 'omics/meta/int_nullable', 'int',
      '{"type": ["integer", "null"]}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_recon_cls, 'ran_at_utc', 'omics/meta/datetime', 'datetime',
      '{"type": "string", "format": "date-time"}'::jsonb, true
    );

    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    SELECT v_recon_cls, m.name, m.descr, 'sql', m.impl_ref, false
    FROM (VALUES
      ('Run', 'Reconcile provider access logs against portal.storage_access_audit and S3 short-lived grants over a UTC window, recording per-location S8 logging status', 'omics_clinical.sp_storage_reconciliation_run'),
      ('Escalate', 'Open a platform/SecurityIncident and attach storage-audit evidence via portal.sp_session_incident_attach_evidence for reconciliation findings', 'omics_clinical.sp_storage_reconciliation_escalate')
    ) AS m(name, descr, impl_ref)
    WHERE NOT EXISTS (
      SELECT 1 FROM "Meta"."Methods" ex WHERE ex."ClassID" = v_recon_cls AND ex."Name" = m.name
    );
  END IF;

  -- S9 methods on omics/StoredObject and omics/ResultsIntake
  SELECT c."ID" INTO v_obj_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StoredObject' LIMIT 1;
  IF v_obj_cls IS NOT NULL THEN
    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    SELECT
      v_obj_cls,
      'ScanMetadata',
      'Tier-2 content scan of stored object keys, provider metadata, manifests, log files, and portal.storage_access_audit keys; opens a platform/SecurityIncident on any PHI or format hit',
      'sql',
      'omics_clinical.sp_stored_object_scan_metadata',
      false
    WHERE NOT EXISTS (
      SELECT 1 FROM "Meta"."Methods" ex WHERE ex."ClassID" = v_obj_cls AND ex."Name" = 'ScanMetadata'
    );
  END IF;

  SELECT c."ID" INTO v_intake_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ResultsIntake' LIMIT 1;
  IF v_intake_cls IS NOT NULL THEN
    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    SELECT
      v_intake_cls,
      'Rescan',
      'Scheduled Tier-2 rescan of results_clinical_record rows against Safe Harbor constraints and PHI deny-patterns; opens a platform/SecurityIncident on any hit',
      'sql',
      'omics_clinical.sp_results_intake_rescan',
      false
    WHERE NOT EXISTS (
      SELECT 1 FROM "Meta"."Methods" ex WHERE ex."ClassID" = v_intake_cls AND ex."Name" = 'Rescan'
    );
  END IF;

  -- S10: omics/StorageRetentionPolicy
  SELECT c."ID" INTO v_ret_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StorageRetentionPolicy' LIMIT 1;
  IF v_ret_cls IS NOT NULL THEN
    UPDATE "Meta"."Classes" SET "AuditReads" = true WHERE "ID" = v_ret_cls;

    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_ret_cls, 'policy_code', 'omics/meta/storage_retention_policy_code', 'string',
      '{"type": "string", "pattern": "^[a-z0-9][a-z0-9._-]{1,63}$"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_ret_cls, 'file_kind_code', 'omics/ref/file_kind', 'string',
      '{"type": "string", "enum": ["fastq", "h5", "qc_json", "manifest", "matrix"], "x-goliath-relation": {"class": "omics/FileKind", "key": "code"}}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_ret_cls, 'location_id', 'omics/ref/storage_location', 'int',
      '{"type": "integer", "x-goliath-relation": {"entity": "omics.storage_location", "class": "omics/StorageLocation", "key": "id"}}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_ret_cls, 'retention_days', 'omics/meta/retention_days', 'int',
      '{"type": "integer", "minimum": 1, "maximum": 36500}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_ret_cls, 'legal_hold', 'omics/meta/bool', 'bool',
      '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_ret_cls, 'legal_hold_reason', 'omics/meta/legal_hold_reason', 'string',
      '{"type": ["string", "null"], "maxLength": 500}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_ret_cls, 'status', 'omics/meta/storage_retention_policy_status', 'string',
      '{"type": "string", "enum": ["ACTIVE", "DISABLED"]}'::jsonb, true
    );

    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    SELECT v_ret_cls, m.name, m.descr, 'sql', m.impl_ref, false
    FROM (VALUES
      ('Upsert', 'Create or update an omics/StorageRetentionPolicy for a FileKind and StorageLocation with RetentionDays and LegalHold', 'omics_clinical.sp_storage_retention_policy_upsert'),
      ('PurgeExpired', 'Delete expired StoredObjects respecting LegalHold and deferring object-locked objects until lock expiry', 'omics_clinical.sp_storage_retention_purge_expired'),
      ('ShredSubject', 'Destroy a subject''s S4 data keys via portal.sp_session_shred_subject and delete/defer all StoredObjects for that subject with reconcilable delete audit entries', 'omics_clinical.sp_storage_retention_shred_subject')
    ) AS m(name, descr, impl_ref)
    WHERE NOT EXISTS (
      SELECT 1 FROM "Meta"."Methods" ex WHERE ex."ClassID" = v_ret_cls AND ex."Name" = m.name
    );
  END IF;

  PERFORM set_config('goliath.meta_defer_view_refresh', 'off', true);
  PERFORM "Meta".sp_backfill_all_class_hierarchies();
END
$register_phase_e2_classes$;

-- ---------------------------------------------------------------------------
-- 3. S6 Backing tables: provider_log_source & append-only provider_access_log
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.provider_log_source (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  meta_obj_id integer NULL,
  source_code varchar(64) NOT NULL UNIQUE
    CHECK (source_code ~ '^[a-z0-9][a-z0-9._-]{1,63}$'),
  location_id integer NOT NULL REFERENCES omics_clinical.storage_location (id) ON DELETE RESTRICT,
  kind varchar(32) NOT NULL
    CHECK (kind IN (
      's3_server_access_log',
      'b2_access_log',
      'azure_storage_log',
      'partner_dua_log_view',
      'qnap_access_log'
    )),
  log_destination_uri varchar(512) NULL,
  expected_delay_minutes integer NOT NULL CHECK (expected_delay_minutes BETWEEN 1 AND 10080),
  last_ingested_at_utc timestamptz NULL,
  log_sharing_required boolean NOT NULL DEFAULT false,
  dua_id integer NULL REFERENCES omics_clinical.data_use_agreement (id) ON DELETE RESTRICT,
  status varchar(16) NOT NULL DEFAULT 'ACTIVE'
    CHECK (status IN ('ACTIVE', 'DISABLED', 'ALERTING')),
  last_gap_incident_obj_id integer NULL,
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  updated_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_omics_provider_log_source_location
  ON omics_clinical.provider_log_source (location_id, status);

COMMENT ON TABLE omics_clinical.provider_log_source IS
  'HIPAA S6 provider access log source definitions bound to provider-logged StorageLocations (and partner DUAs when LogSharingRequired).';

REVOKE ALL ON omics_clinical.provider_log_source FROM PUBLIC;

-- Append-only provider-access ledger (M3 / M8): NO object content, exact-once deduplicated.
CREATE TABLE IF NOT EXISTS omics_clinical.provider_access_log (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source_id integer NOT NULL REFERENCES omics_clinical.provider_log_source (id) ON DELETE RESTRICT,
  location_id integer NOT NULL REFERENCES omics_clinical.storage_location (id) ON DELETE RESTRICT,
  provider_event_id varchar(128) NOT NULL,
  dedupe_sha256 text NOT NULL UNIQUE CHECK (dedupe_sha256 ~ '^[0-9a-f]{64}$'),
  requester varchar(128) NOT NULL CHECK (length(btrim(requester)) BETWEEN 1 AND 128),
  operation varchar(32) NOT NULL
    CHECK (operation IN ('read', 'write', 'list', 'delete', 'head', 'copy', 'presign')),
  object_key varchar(256) NOT NULL CHECK (length(btrim(object_key)) BETWEEN 1 AND 256),
  accessed_at_utc timestamptz NOT NULL,
  result varchar(32) NOT NULL CHECK (result IN ('allowed', 'denied', 'error')),
  http_status smallint NULL CHECK (http_status IS NULL OR http_status BETWEEN 100 AND 599),
  bytes_transferred bigint NULL CHECK (bytes_transferred IS NULL OR bytes_transferred >= 0),
  ingested_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_omics_provider_access_log_loc_time
  ON omics_clinical.provider_access_log (location_id, accessed_at_utc DESC);
CREATE INDEX IF NOT EXISTS ix_omics_provider_access_log_key_op
  ON omics_clinical.provider_access_log (location_id, object_key, operation, accessed_at_utc DESC);

COMMENT ON TABLE omics_clinical.provider_access_log IS
  'HIPAA S6 append-only, exact-once deduplicated provider access ledger (requester, operation, key, timestamp UTC, result; no object content).';

REVOKE ALL ON omics_clinical.provider_access_log FROM PUBLIC;

CREATE OR REPLACE FUNCTION omics_clinical.fn_provider_access_log_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  RAISE EXCEPTION 'omics_clinical.provider_access_log is append-only'
    USING ERRCODE = 'insufficient_privilege';
END;
$$;

DO $register_provider_access_ledger$
BEGIN
  IF to_regprocedure('portal.sp_ledger_register(text,regclass,text,text,text[])') IS NOT NULL THEN
    DROP TRIGGER IF EXISTS trg_provider_access_log_guard ON omics_clinical.provider_access_log;
    DROP TRIGGER IF EXISTS trg_provider_access_log_no_truncate ON omics_clinical.provider_access_log;
    PERFORM portal.sp_ledger_register(
      'omics_clinical.provider_access_log',
      'omics_clinical.provider_access_log'::regclass,
      'id',
      'GoliathOmics S6 append-only provider storage access ledger (M3)'
    );
  ELSE
    CREATE OR REPLACE TRIGGER trg_provider_access_log_guard
      BEFORE UPDATE OR DELETE ON omics_clinical.provider_access_log
      FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_provider_access_log_guard();
    CREATE OR REPLACE TRIGGER trg_provider_access_log_no_truncate
      BEFORE TRUNCATE ON omics_clinical.provider_access_log
      FOR EACH STATEMENT EXECUTE FUNCTION omics_clinical.fn_provider_access_log_guard();
  END IF;
END
$register_provider_access_ledger$;

-- S6 partner read-only coded log view (for DUAs with LogSharingRequired = true).
CREATE OR REPLACE VIEW omics_clinical.v_partner_coded_provider_access_log AS
SELECT
  pal.id,
  pls.source_code,
  sl.location_code,
  pls.dua_id,
  pal.operation,
  pal.object_key,
  pal.accessed_at_utc,
  pal.result,
  pal.bytes_transferred,
  pal.ingested_at_utc
FROM omics_clinical.provider_access_log pal
JOIN omics_clinical.provider_log_source pls ON pls.id = pal.source_id
JOIN omics_clinical.storage_location sl ON sl.id = pal.location_id
WHERE pls.log_sharing_required = true;

COMMENT ON VIEW omics_clinical.v_partner_coded_provider_access_log IS
  'HIPAA S6 read-only coded provider access log view for partner DUAs with LogSharingRequired = true (omits raw requester credentials and object content).';

-- ---------------------------------------------------------------------------
-- 4. S7 Backing tables: storage_reconciliation, findings & location summary
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.storage_reconciliation (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  meta_obj_id integer NULL,
  window_start_utc timestamptz NOT NULL,
  window_end_utc timestamptz NOT NULL,
  matched_count integer NOT NULL DEFAULT 0 CHECK (matched_count >= 0),
  unmatched_provider_count integer NOT NULL DEFAULT 0 CHECK (unmatched_provider_count >= 0),
  expired_grant_access_count integer NOT NULL DEFAULT 0 CHECK (expired_grant_access_count >= 0),
  missing_log_window_count integer NOT NULL DEFAULT 0 CHECK (missing_log_window_count >= 0),
  unused_grant_count integer NOT NULL DEFAULT 0 CHECK (unused_grant_count >= 0),
  logged_location_count integer NOT NULL DEFAULT 0 CHECK (logged_location_count >= 0),
  unlogged_location_count integer NOT NULL DEFAULT 0 CHECK (unlogged_location_count >= 0),
  status varchar(24) NOT NULL DEFAULT 'CLEAN'
    CHECK (status IN ('CLEAN', 'FINDINGS_DETECTED', 'ESCALATED')),
  incident_obj_id integer NULL,
  ran_at_utc timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_storage_reconciliation_window CHECK (window_end_utc > window_start_utc)
);

CREATE INDEX IF NOT EXISTS ix_omics_storage_reconciliation_window
  ON omics_clinical.storage_reconciliation (window_end_utc DESC);

REVOKE ALL ON omics_clinical.storage_reconciliation FROM PUBLIC;

CREATE TABLE IF NOT EXISTS omics_clinical.storage_reconciliation_finding (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  reconciliation_id bigint NOT NULL REFERENCES omics_clinical.storage_reconciliation (id) ON DELETE RESTRICT,
  location_id integer NULL REFERENCES omics_clinical.storage_location (id) ON DELETE RESTRICT,
  finding_kind varchar(32) NOT NULL
    CHECK (finding_kind IN (
      'unmatched_provider_access',
      'access_after_grant_expiry',
      'missing_log_window',
      'unused_grant'
    )),
  provider_log_id bigint NULL REFERENCES omics_clinical.provider_access_log (id) ON DELETE RESTRICT,
  storage_audit_id bigint NULL,
  object_key varchar(256) NULL,
  operation varchar(32) NULL,
  event_at_utc timestamptz NULL,
  detail_code varchar(64) NOT NULL,
  recorded_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_omics_storage_recon_finding_recon
  ON omics_clinical.storage_reconciliation_finding (reconciliation_id, finding_kind);

REVOKE ALL ON omics_clinical.storage_reconciliation_finding FROM PUBLIC;

CREATE TABLE IF NOT EXISTS omics_clinical.storage_reconciliation_location (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  reconciliation_id bigint NOT NULL REFERENCES omics_clinical.storage_reconciliation (id) ON DELETE RESTRICT,
  location_id integer NOT NULL REFERENCES omics_clinical.storage_location (id) ON DELETE RESTRICT,
  location_code varchar(64) NOT NULL,
  supports_access_logs boolean NOT NULL,
  non_logging_policy varchar(32) NOT NULL,
  has_active_log_source boolean NOT NULL DEFAULT false,
  provider_event_count integer NOT NULL DEFAULT 0 CHECK (provider_event_count >= 0),
  worker_audit_count integer NOT NULL DEFAULT 0 CHECK (worker_audit_count >= 0),
  CONSTRAINT uq_omics_storage_recon_loc UNIQUE (reconciliation_id, location_id)
);

REVOKE ALL ON omics_clinical.storage_reconciliation_location FROM PUBLIC;

-- ---------------------------------------------------------------------------
-- 5. S9 Backing table: append-only tier2_content_scan_ledger (closed codes only)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.tier2_content_scan_ledger (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  scan_kind varchar(32) NOT NULL
    CHECK (scan_kind IN ('stored_object_metadata', 'results_intake_rescan')),
  target_source varchar(32) NOT NULL
    CHECK (target_source IN (
      'stored_object_key',
      'stored_object_subject_code',
      'provider_metadata',
      'manifest',
      'log_file',
      'storage_access_audit_key',
      'results_clinical_record'
    )),
  target_ref varchar(128) NOT NULL,
  rule_hit varchar(64) NOT NULL,
  incident_obj_id integer NULL,
  scanned_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_omics_tier2_scan_ledger_time
  ON omics_clinical.tier2_content_scan_ledger (scanned_at_utc DESC);

COMMENT ON TABLE omics_clinical.tier2_content_scan_ledger IS
  'HIPAA S9 append-only Tier-2 content scan ledger (closed rule codes and target references only; never stores raw PHI values).';

REVOKE ALL ON omics_clinical.tier2_content_scan_ledger FROM PUBLIC;

CREATE OR REPLACE FUNCTION omics_clinical.fn_tier2_content_scan_ledger_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  RAISE EXCEPTION 'omics_clinical.tier2_content_scan_ledger is append-only'
    USING ERRCODE = 'insufficient_privilege';
END;
$$;

DO $register_tier2_scan_ledger$
BEGIN
  IF to_regprocedure('portal.sp_ledger_register(text,regclass,text,text,text[])') IS NOT NULL THEN
    DROP TRIGGER IF EXISTS trg_tier2_content_scan_ledger_guard ON omics_clinical.tier2_content_scan_ledger;
    DROP TRIGGER IF EXISTS trg_tier2_content_scan_ledger_no_truncate ON omics_clinical.tier2_content_scan_ledger;
    PERFORM portal.sp_ledger_register(
      'omics_clinical.tier2_content_scan_ledger',
      'omics_clinical.tier2_content_scan_ledger'::regclass,
      'id',
      'GoliathOmics S9 append-only Tier-2 content scan ledger'
    );
  ELSE
    CREATE OR REPLACE TRIGGER trg_tier2_content_scan_ledger_guard
      BEFORE UPDATE OR DELETE ON omics_clinical.tier2_content_scan_ledger
      FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_tier2_content_scan_ledger_guard();
    CREATE OR REPLACE TRIGGER trg_tier2_content_scan_ledger_no_truncate
      BEFORE TRUNCATE ON omics_clinical.tier2_content_scan_ledger
      FOR EACH STATEMENT EXECUTE FUNCTION omics_clinical.fn_tier2_content_scan_ledger_guard();
  END IF;
END
$register_tier2_scan_ledger$;

-- ---------------------------------------------------------------------------
-- 6. S10 Backing tables: storage_retention_policy & deferred deletions
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.storage_retention_policy (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  meta_obj_id integer NULL,
  policy_code varchar(64) NOT NULL UNIQUE
    CHECK (policy_code ~ '^[a-z0-9][a-z0-9._-]{1,63}$'),
  file_kind_code varchar(32) NOT NULL
    REFERENCES omics_clinical.file_kind (code) ON DELETE RESTRICT
    CHECK (file_kind_code <> 'bam'),
  location_id integer NOT NULL REFERENCES omics_clinical.storage_location (id) ON DELETE RESTRICT,
  retention_days integer NOT NULL CHECK (retention_days BETWEEN 1 AND 36500),
  legal_hold boolean NOT NULL DEFAULT false,
  legal_hold_reason text NULL CHECK (legal_hold_reason IS NULL OR length(legal_hold_reason) <= 500),
  status varchar(16) NOT NULL DEFAULT 'ACTIVE'
    CHECK (status IN ('ACTIVE', 'DISABLED')),
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  updated_at_utc timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_omics_storage_retention_loc_kind UNIQUE (location_id, file_kind_code)
);

REVOKE ALL ON omics_clinical.storage_retention_policy FROM PUBLIC;

CREATE TABLE IF NOT EXISTS omics_clinical.stored_object_deferred_deletion (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  stored_object_id bigint NOT NULL UNIQUE REFERENCES omics_clinical.stored_object (id) ON DELETE RESTRICT,
  policy_id integer NULL REFERENCES omics_clinical.storage_retention_policy (id) ON DELETE RESTRICT,
  subject_code varchar(64) NOT NULL,
  reason_code varchar(32) NOT NULL CHECK (reason_code IN ('retention_expired', 'subject_shred')),
  locked_until_utc timestamptz NOT NULL,
  scheduled_at_utc timestamptz NOT NULL DEFAULT now(),
  executed_at_utc timestamptz NULL,
  status varchar(24) NOT NULL DEFAULT 'PENDING_LOCK_EXPIRY'
    CHECK (status IN ('PENDING_LOCK_EXPIRY', 'EXECUTED', 'CANCELLED'))
);

CREATE INDEX IF NOT EXISTS ix_omics_deferred_del_pending
  ON omics_clinical.stored_object_deferred_deletion (status, locked_until_utc);

REVOKE ALL ON omics_clinical.stored_object_deferred_deletion FROM PUBLIC;

-- ---------------------------------------------------------------------------
-- 7. S6 SQL Meta methods: ProviderLogSource (Upsert, Ingest, CheckDeliveryGap)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.sp_provider_log_source_upsert(
  p_source_code text,
  p_location_id integer,
  p_kind text,
  p_expected_delay_minutes integer,
  p_log_destination_uri text DEFAULT NULL,
  p_log_sharing_required boolean DEFAULT false,
  p_dua_id integer DEFAULT NULL,
  p_status text DEFAULT 'ACTIVE'
)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_code text := lower(btrim(COALESCE(p_source_code, '')));
  v_kind text := lower(btrim(COALESCE(p_kind, '')));
  v_dest text := NULLIF(btrim(COALESCE(p_log_destination_uri, '')), '');
  v_status text := upper(btrim(COALESCE(p_status, 'ACTIVE')));
  v_loc record;
  v_dua record;
  v_id integer;
  v_meta_obj_id integer;
  v_cls integer;
  v_doc jsonb;
BEGIN
  SELECT * INTO v_loc
  FROM omics_clinical.storage_location l
  WHERE l.id = p_location_id;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'storage_location_not_found: id=%', p_location_id
      USING ERRCODE = '23503';
  END IF;

  IF NOT v_loc.supports_access_logs OR v_loc.non_logging_policy <> 'provider_logged' THEN
    RAISE EXCEPTION
      'provider_log_source_requires_logged_location: location % has supports_access_logs=% non_logging_policy=%',
      v_loc.location_code, v_loc.supports_access_logs, v_loc.non_logging_policy
      USING ERRCODE = '23514';
  END IF;

  -- Server-side access logs must be delivered to an isolated destination workers cannot reach.
  IF v_dest IS NOT NULL AND v_loc.endpoint IS NOT NULL AND lower(v_dest) = lower(v_loc.endpoint) THEN
    RAISE EXCEPTION
      'provider_log_destination_must_be_isolated_from_worker_endpoint: source %', v_code
      USING ERRCODE = '23514';
  END IF;

  IF COALESCE(p_log_sharing_required, false) AND p_dua_id IS NOT NULL THEN
    SELECT * INTO v_dua
    FROM omics_clinical.data_use_agreement d
    WHERE d.id = p_dua_id;
    IF NOT FOUND OR NOT v_dua.log_sharing_required THEN
      RAISE EXCEPTION
        'partner_dua_log_sharing_required_mismatch: dua_id=%', p_dua_id
        USING ERRCODE = '23514';
    END IF;
  END IF;

  INSERT INTO omics_clinical.provider_log_source (
    source_code, location_id, kind, log_destination_uri, expected_delay_minutes,
    log_sharing_required, dua_id, status, updated_at_utc
  ) VALUES (
    v_code, p_location_id, v_kind, v_dest, p_expected_delay_minutes,
    COALESCE(p_log_sharing_required, false), p_dua_id, v_status, now()
  )
  ON CONFLICT (source_code) DO UPDATE SET
    location_id = EXCLUDED.location_id,
    kind = EXCLUDED.kind,
    log_destination_uri = EXCLUDED.log_destination_uri,
    expected_delay_minutes = EXCLUDED.expected_delay_minutes,
    log_sharing_required = EXCLUDED.log_sharing_required,
    dua_id = EXCLUDED.dua_id,
    status = EXCLUDED.status,
    updated_at_utc = now()
  RETURNING id, meta_obj_id INTO v_id, v_meta_obj_id;

  SELECT c."ID" INTO v_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ProviderLogSource' LIMIT 1;
  IF v_cls IS NOT NULL THEN
    v_doc := jsonb_build_object(
      'source_code', v_code,
      'location_id', p_location_id,
      'kind', v_kind,
      'log_destination_uri', v_dest,
      'expected_delay_minutes', p_expected_delay_minutes,
      'last_ingested_at_utc', NULL,
      'log_sharing_required', COALESCE(p_log_sharing_required, false),
      'dua_id', p_dua_id,
      'status', v_status,
      'last_gap_incident_obj_id', NULL
    );
    IF v_meta_obj_id IS NULL THEN
      v_meta_obj_id := "Meta".sp_obj_insert(v_cls, v_doc);
      UPDATE omics_clinical.provider_log_source SET meta_obj_id = v_meta_obj_id WHERE id = v_id;
    ELSE
      PERFORM "Meta".sp_obj_update(v_meta_obj_id, "Meta".fn_merged_obj_document(v_meta_obj_id) || v_doc);
    END IF;
  END IF;

  RETURN v_id;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_provider_log_ingest(
  p_source_id integer,
  p_entries jsonb,
  p_ingested_at_utc timestamptz DEFAULT now()
)
RETURNS TABLE (
  ingested_count integer,
  duplicate_count integer,
  last_ingested_at_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_src record;
  v_now timestamptz := COALESCE(p_ingested_at_utc, now());
  v_elem jsonb;
  v_event_id text;
  v_requester text;
  v_operation text;
  v_object_key text;
  v_accessed_at timestamptz;
  v_result text;
  v_http_status smallint;
  v_bytes bigint;
  v_dedupe text;
  v_inserted integer := 0;
  v_dupes integer := 0;
  v_row_count integer;
  v_new_last timestamptz;
BEGIN
  SELECT * INTO v_src
  FROM omics_clinical.provider_log_source s
  WHERE s.id = p_source_id
  FOR UPDATE;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'provider_log_source_not_found: id=%', p_source_id
      USING ERRCODE = 'P0002';
  END IF;

  IF v_src.status = 'DISABLED' THEN
    RAISE EXCEPTION 'provider_log_source_disabled: id=%', p_source_id
      USING ERRCODE = '22023';
  END IF;

  IF p_entries IS NULL OR jsonb_typeof(p_entries) <> 'array' THEN
    RAISE EXCEPTION 'provider_log_entries_must_be_array'
      USING ERRCODE = '22023';
  END IF;

  FOR v_elem IN SELECT value FROM jsonb_array_elements(p_entries)
  LOOP
    -- Never accept object content fields in provider access logs.
    IF v_elem ? 'content' OR v_elem ? 'body' OR v_elem ? 'payload' THEN
      RAISE EXCEPTION 'provider_log_must_not_contain_object_content'
        USING ERRCODE = '22023';
    END IF;

    v_requester := btrim(COALESCE(v_elem ->> 'requester', ''));
    v_operation := lower(btrim(COALESCE(v_elem ->> 'operation', '')));
    v_object_key := btrim(COALESCE(v_elem ->> 'object_key', ''));
    v_accessed_at := (v_elem ->> 'accessed_at_utc')::timestamptz;
    v_result := lower(btrim(COALESCE(v_elem ->> 'result', 'allowed')));
    v_http_status := NULLIF(btrim(COALESCE(v_elem ->> 'http_status', '')), '')::smallint;
    v_bytes := NULLIF(btrim(COALESCE(v_elem ->> 'bytes_transferred', '')), '')::bigint;
    v_event_id := NULLIF(btrim(COALESCE(v_elem ->> 'provider_event_id', '')), '');

    IF v_requester = '' OR v_operation = '' OR v_object_key = '' OR v_accessed_at IS NULL THEN
      RAISE EXCEPTION 'provider_log_entry_missing_required_fields'
        USING ERRCODE = '22023';
    END IF;

    v_dedupe := encode(
      sha256(
        convert_to(
          v_src.id::text || '|' || COALESCE(v_event_id, '') || '|' || v_requester || '|' ||
          v_operation || '|' || v_object_key || '|' ||
          to_char(v_accessed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') || '|' || v_result,
          'UTF8'
        )
      ),
      'hex'
    );

    IF v_event_id IS NULL THEN
      v_event_id := substr(v_dedupe, 1, 32);
    END IF;

    IF EXISTS (
      SELECT 1 FROM omics_clinical.provider_access_log pal WHERE pal.dedupe_sha256 = v_dedupe
    ) THEN
      v_dupes := v_dupes + 1;
      CONTINUE;
    END IF;

    INSERT INTO omics_clinical.provider_access_log (
      source_id, location_id, provider_event_id, dedupe_sha256,
      requester, operation, object_key, accessed_at_utc, result,
      http_status, bytes_transferred, ingested_at_utc
    ) VALUES (
      v_src.id, v_src.location_id, v_event_id, v_dedupe,
      v_requester, v_operation, v_object_key, v_accessed_at, v_result,
      v_http_status, v_bytes, v_now
    );

    v_inserted := v_inserted + 1;
  END LOOP;

  v_new_last := GREATEST(COALESCE(v_src.last_ingested_at_utc, v_now), v_now);

  UPDATE omics_clinical.provider_log_source
  SET last_ingested_at_utc = v_new_last,
      status = CASE WHEN status = 'ALERTING' THEN 'ACTIVE' ELSE status END,
      updated_at_utc = v_now
  WHERE id = v_src.id;

  IF v_src.meta_obj_id IS NOT NULL THEN
    PERFORM "Meta".sp_obj_update(
      v_src.meta_obj_id,
      "Meta".fn_merged_obj_document(v_src.meta_obj_id) || jsonb_build_object(
        'last_ingested_at_utc', to_char(v_new_last, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'status', CASE WHEN v_src.status = 'ALERTING' THEN 'ACTIVE' ELSE v_src.status END
      )
    );
  END IF;

  RETURN QUERY SELECT v_inserted, v_dupes, v_new_last;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_provider_log_check_delivery_gap(
  p_source_id integer,
  p_session_token text,
  p_now_utc timestamptz DEFAULT now()
)
RETURNS TABLE (
  gap_detected boolean,
  delay_minutes integer,
  incident_obj_id integer,
  notification_deadline_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_src record;
  v_now timestamptz := COALESCE(p_now_utc, now());
  v_ref_ts timestamptz;
  v_delay integer;
  v_inc_id integer;
  v_deadline timestamptz;
BEGIN
  SELECT * INTO v_src
  FROM omics_clinical.provider_log_source s
  WHERE s.id = p_source_id
  FOR UPDATE;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'provider_log_source_not_found: id=%', p_source_id
      USING ERRCODE = 'P0002';
  END IF;

  v_ref_ts := COALESCE(v_src.last_ingested_at_utc, v_src.created_at_utc);
  v_delay := GREATEST(0, floor(EXTRACT(EPOCH FROM (v_now - v_ref_ts)) / 60.0)::integer);

  IF v_delay <= v_src.expected_delay_minutes THEN
    RETURN QUERY SELECT false, v_delay, NULL::integer, NULL::timestamptz;
    RETURN;
  END IF;

  IF NULLIF(btrim(COALESCE(p_session_token, '')), '') IS NULL THEN
    RAISE EXCEPTION 'security_admin_session_required_to_open_log_gap_incident'
      USING ERRCODE = '42501';
  END IF;

  SELECT inc.incident_obj_id, inc.notification_deadline_utc
  INTO v_inc_id, v_deadline
  FROM portal.sp_session_incident_open(
    p_session_token,
    'Provider access log delivery gap: ' || v_src.source_code,
    'availability',
    'high',
    v_now,
    ARRAY['omics/ProviderLogSource'],
    1,
    format(
      'Provider log source %s (location_id=%s) exceeded expected_delay_minutes=%s (observed_delay_minutes=%s)',
      v_src.source_code, v_src.location_id, v_src.expected_delay_minutes, v_delay
    ),
    false
  ) AS inc;

  UPDATE omics_clinical.provider_log_source
  SET status = 'ALERTING',
      last_gap_incident_obj_id = v_inc_id,
      updated_at_utc = v_now
  WHERE id = v_src.id;

  IF v_src.meta_obj_id IS NOT NULL THEN
    PERFORM "Meta".sp_obj_update(
      v_src.meta_obj_id,
      "Meta".fn_merged_obj_document(v_src.meta_obj_id) || jsonb_build_object(
        'status', 'ALERTING',
        'last_gap_incident_obj_id', v_inc_id
      )
    );
  END IF;

  RETURN QUERY SELECT true, v_delay, v_inc_id, v_deadline;
END;
$$;

-- ---------------------------------------------------------------------------
-- 8. S7 SQL Meta methods: StorageReconciliation (Run, Escalate)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.sp_storage_reconciliation_escalate(
  p_reconciliation_id bigint,
  p_session_token text
)
RETURNS TABLE (
  incident_obj_id integer,
  notification_deadline_utc timestamptz,
  attached_access_count integer,
  attached_storage_count integer
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_rec record;
  v_inc_id integer;
  v_deadline timestamptz;
  v_acc_cnt integer := 0;
  v_sto_cnt integer := 0;
  v_cat text;
  v_affected integer;
  v_risk text;
BEGIN
  SELECT * INTO v_rec
  FROM omics_clinical.storage_reconciliation r
  WHERE r.id = p_reconciliation_id
  FOR UPDATE;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'storage_reconciliation_not_found: id=%', p_reconciliation_id
      USING ERRCODE = 'P0002';
  END IF;

  v_affected := v_rec.unmatched_provider_count + v_rec.expired_grant_access_count + v_rec.missing_log_window_count;
  IF v_affected = 0 THEN
    RAISE EXCEPTION 'storage_reconciliation_has_no_escalatable_findings: id=%', p_reconciliation_id
      USING ERRCODE = '22023';
  END IF;

  IF NULLIF(btrim(COALESCE(p_session_token, '')), '') IS NULL THEN
    RAISE EXCEPTION 'security_admin_session_required_to_escalate_reconciliation'
      USING ERRCODE = '42501';
  END IF;

  v_cat := CASE
    WHEN v_rec.unmatched_provider_count > 0 OR v_rec.expired_grant_access_count > 0 THEN 'unauthorized_access'
    ELSE 'availability'
  END;

  v_risk := format(
    'Storage reconciliation id=%s window=[%s, %s]: unmatched_provider=%s, expired_grant_access=%s, missing_log_windows=%s, unused_grants=%s',
    v_rec.id,
    to_char(v_rec.window_start_utc, 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
    to_char(v_rec.window_end_utc, 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
    v_rec.unmatched_provider_count,
    v_rec.expired_grant_access_count,
    v_rec.missing_log_window_count,
    v_rec.unused_grant_count
  );

  SELECT inc.incident_obj_id, inc.notification_deadline_utc
  INTO v_inc_id, v_deadline
  FROM portal.sp_session_incident_open(
    p_session_token,
    format('Storage access reconciliation mismatch (run #%s)', v_rec.id),
    v_cat,
    'high',
    v_rec.ran_at_utc,
    ARRAY['omics/StorageReconciliation', 'omics/StoredObject'],
    v_affected,
    v_risk,
    false
  ) AS inc;

  SELECT ev.attached_access_count, ev.attached_storage_count
  INTO v_acc_cnt, v_sto_cnt
  FROM portal.sp_session_incident_attach_evidence(
    p_session_token,
    v_inc_id,
    v_rec.window_start_utc,
    v_rec.window_end_utc,
    NULL,
    'omics/StoredObject',
    NULL
  ) AS ev;

  UPDATE omics_clinical.storage_reconciliation
  SET status = 'ESCALATED',
      incident_obj_id = v_inc_id
  WHERE id = v_rec.id;

  IF v_rec.meta_obj_id IS NOT NULL THEN
    PERFORM "Meta".sp_obj_update(
      v_rec.meta_obj_id,
      "Meta".fn_merged_obj_document(v_rec.meta_obj_id) || jsonb_build_object(
        'status', 'ESCALATED',
        'incident_obj_id', v_inc_id
      )
    );
  END IF;

  RETURN QUERY SELECT v_inc_id, v_deadline, v_acc_cnt, v_sto_cnt;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_storage_reconciliation_run(
  p_window_start_utc timestamptz,
  p_window_end_utc timestamptz,
  p_time_tolerance_seconds integer DEFAULT 300,
  p_grant_ttl_seconds integer DEFAULT 900,
  p_session_token text DEFAULT NULL,
  p_ran_at_utc timestamptz DEFAULT now()
)
RETURNS TABLE (
  reconciliation_id bigint,
  matched_count integer,
  unmatched_provider_count integer,
  expired_grant_access_count integer,
  missing_log_window_count integer,
  unused_grant_count integer,
  logged_location_count integer,
  unlogged_location_count integer,
  status text,
  incident_obj_id integer
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_now timestamptz := COALESCE(p_ran_at_utc, now());
  v_tol interval := make_interval(secs => GREATEST(0, COALESCE(p_time_tolerance_seconds, 300)));
  v_ttl interval := make_interval(secs => GREATEST(1, COALESCE(p_grant_ttl_seconds, 900)));
  v_rec_id bigint;
  v_matched integer := 0;
  v_unmatched integer := 0;
  v_expired integer := 0;
  v_missing integer := 0;
  v_unused integer := 0;
  v_logged_locs integer := 0;
  v_unlogged_locs integer := 0;
  v_status text := 'CLEAN';
  v_inc_id integer := NULL;
  v_cls integer;
  v_meta_obj_id integer;
  v_doc jsonb;
  v_pl record;
  v_has_audit boolean;
  v_has_any_prior_grant boolean;
  v_has_valid_grant boolean;
  v_grant record;
  v_src record;
  v_esc record;
BEGIN
  IF p_window_start_utc IS NULL OR p_window_end_utc IS NULL OR p_window_end_utc <= p_window_start_utc THEN
    RAISE EXCEPTION 'invalid_reconciliation_window'
      USING ERRCODE = '22023';
  END IF;

  INSERT INTO omics_clinical.storage_reconciliation (
    window_start_utc, window_end_utc, ran_at_utc
  ) VALUES (
    p_window_start_utc, p_window_end_utc, v_now
  )
  RETURNING id INTO v_rec_id;

  -- S8: record every active/disabled StorageLocation's logging status in this reconciliation run.
  INSERT INTO omics_clinical.storage_reconciliation_location (
    reconciliation_id, location_id, location_code, supports_access_logs,
    non_logging_policy, has_active_log_source, provider_event_count, worker_audit_count
  )
  SELECT
    v_rec_id,
    l.id,
    l.location_code,
    l.supports_access_logs,
    l.non_logging_policy,
    EXISTS (
      SELECT 1 FROM omics_clinical.provider_log_source s
      WHERE s.location_id = l.id AND s.status <> 'DISABLED'
    ),
    (
      SELECT count(*)::integer FROM omics_clinical.provider_access_log pal
      WHERE pal.location_id = l.id
        AND pal.accessed_at_utc >= p_window_start_utc
        AND pal.accessed_at_utc <= p_window_end_utc
    ),
    (
      SELECT count(*)::integer FROM portal.storage_access_audit a
      WHERE (
          a.storage_endpoint_name = l.storage_endpoint_name
          OR a.storage_endpoint_name = l.location_code
          OR (l.bucket_or_share IS NOT NULL AND a.bucket_or_container = l.bucket_or_share)
        )
        AND a.operation NOT IN ('credential_issue', 'data_key_issue', 'data_key_release')
        AND a.recorded_at_utc >= p_window_start_utc
        AND a.recorded_at_utc <= p_window_end_utc
    )
  FROM omics_clinical.storage_location l
  WHERE l.status <> 'RETIRED';

  SELECT
    count(*) FILTER (WHERE srl.supports_access_logs)::integer,
    count(*) FILTER (WHERE NOT srl.supports_access_logs)::integer
  INTO v_logged_locs, v_unlogged_locs
  FROM omics_clinical.storage_reconciliation_location srl
  WHERE srl.reconciliation_id = v_rec_id;

  -- Match every provider access log row in the window against portal.storage_access_audit & S3 grants.
  FOR v_pl IN
    SELECT pal.*, l.location_code, l.storage_endpoint_name, l.bucket_or_share, l.supports_scoped_credentials
    FROM omics_clinical.provider_access_log pal
    JOIN omics_clinical.storage_location l ON l.id = pal.location_id
    WHERE l.supports_access_logs = true
      AND pal.accessed_at_utc >= p_window_start_utc
      AND pal.accessed_at_utc <= p_window_end_utc
    ORDER BY pal.accessed_at_utc, pal.id
  LOOP
    SELECT EXISTS (
      SELECT 1
      FROM portal.storage_access_audit a
      WHERE (
          a.storage_endpoint_name = v_pl.storage_endpoint_name
          OR a.storage_endpoint_name = v_pl.location_code
          OR (v_pl.bucket_or_share IS NOT NULL AND a.bucket_or_container = v_pl.bucket_or_share)
        )
        AND a.object_key = v_pl.object_key
        AND a.operation = v_pl.operation
        AND a.operation NOT IN ('credential_issue', 'data_key_issue', 'data_key_release')
        AND a.recorded_at_utc >= v_pl.accessed_at_utc - v_tol
        AND a.recorded_at_utc <= v_pl.accessed_at_utc + v_tol
    ) INTO v_has_audit;

    IF v_has_audit THEN
      v_matched := v_matched + 1;
    ELSE
      v_unmatched := v_unmatched + 1;
      INSERT INTO omics_clinical.storage_reconciliation_finding (
        reconciliation_id, location_id, finding_kind, provider_log_id,
        object_key, operation, event_at_utc, detail_code
      ) VALUES (
        v_rec_id, v_pl.location_id, 'unmatched_provider_access', v_pl.id,
        v_pl.object_key, v_pl.operation, v_pl.accessed_at_utc, 'no_matching_storage_access_audit'
      );
    END IF;

    -- S3 grant expiry check: if grants exist for this endpoint, verify access occurred before grant expiry.
    IF v_pl.supports_scoped_credentials THEN
      SELECT EXISTS (
        SELECT 1
        FROM portal.storage_access_audit g
        WHERE g.operation = 'credential_issue'
          AND g.outcome = 'allowed'
          AND (g.storage_endpoint_name = v_pl.storage_endpoint_name OR g.storage_endpoint_name = v_pl.location_code)
          AND (g.object_key = '*' OR v_pl.object_key LIKE g.object_key || '%')
          AND g.recorded_at_utc <= v_pl.accessed_at_utc
      ) INTO v_has_any_prior_grant;

      IF v_has_any_prior_grant THEN
        SELECT EXISTS (
          SELECT 1
          FROM portal.storage_access_audit g
          WHERE g.operation = 'credential_issue'
            AND g.outcome = 'allowed'
            AND (g.storage_endpoint_name = v_pl.storage_endpoint_name OR g.storage_endpoint_name = v_pl.location_code)
            AND (g.object_key = '*' OR v_pl.object_key LIKE g.object_key || '%')
            AND g.recorded_at_utc <= v_pl.accessed_at_utc
            AND v_pl.accessed_at_utc <= g.recorded_at_utc + v_ttl
        ) INTO v_has_valid_grant;

        IF NOT v_has_valid_grant THEN
          v_expired := v_expired + 1;
          INSERT INTO omics_clinical.storage_reconciliation_finding (
            reconciliation_id, location_id, finding_kind, provider_log_id,
            object_key, operation, event_at_utc, detail_code
          ) VALUES (
            v_rec_id, v_pl.location_id, 'access_after_grant_expiry', v_pl.id,
            v_pl.object_key, v_pl.operation, v_pl.accessed_at_utc, 'provider_access_after_grant_ttl'
          );
        END IF;
      END IF;
    END IF;
  END LOOP;

  -- Unused S3 grants in the window.
  FOR v_grant IN
    SELECT g.*, l.id AS location_id
    FROM portal.storage_access_audit g
    JOIN omics_clinical.storage_location l
      ON l.supports_access_logs = true
     AND l.status <> 'RETIRED'
     AND (g.storage_endpoint_name = l.storage_endpoint_name OR g.storage_endpoint_name = l.location_code)
    WHERE g.operation = 'credential_issue'
      AND g.outcome = 'allowed'
      AND g.recorded_at_utc >= p_window_start_utc
      AND g.recorded_at_utc <= p_window_end_utc
  LOOP
    IF NOT EXISTS (
      SELECT 1
      FROM portal.storage_access_audit a
      WHERE a.storage_endpoint_name = v_grant.storage_endpoint_name
        AND a.operation NOT IN ('credential_issue', 'data_key_issue', 'data_key_release')
        AND a.recorded_at_utc >= v_grant.recorded_at_utc
        AND a.recorded_at_utc <= v_grant.recorded_at_utc + v_ttl
        AND (v_grant.object_key = '*' OR a.object_key LIKE v_grant.object_key || '%')
    ) AND NOT EXISTS (
      SELECT 1
      FROM omics_clinical.provider_access_log pal
      WHERE pal.location_id = v_grant.location_id
        AND pal.accessed_at_utc >= v_grant.recorded_at_utc
        AND pal.accessed_at_utc <= v_grant.recorded_at_utc + v_ttl
        AND (v_grant.object_key = '*' OR pal.object_key LIKE v_grant.object_key || '%')
    ) THEN
      v_unused := v_unused + 1;
      INSERT INTO omics_clinical.storage_reconciliation_finding (
        reconciliation_id, location_id, finding_kind, storage_audit_id,
        object_key, operation, event_at_utc, detail_code
      ) VALUES (
        v_rec_id, v_grant.location_id, 'unused_grant', v_grant.audit_id,
        v_grant.object_key, 'credential_issue', v_grant.recorded_at_utc, 'grant_issued_without_access'
      );
    END IF;
  END LOOP;

  -- Missing log windows for active provider log sources.
  FOR v_src IN
    SELECT s.*
    FROM omics_clinical.provider_log_source s
    JOIN omics_clinical.storage_location l ON l.id = s.location_id
    WHERE s.status <> 'DISABLED'
      AND l.status = 'ACTIVE'
      AND l.supports_access_logs = true
  LOOP
    IF v_src.last_ingested_at_utc IS NULL
       OR v_src.last_ingested_at_utc < p_window_end_utc - make_interval(mins => v_src.expected_delay_minutes) THEN
      v_missing := v_missing + 1;
      INSERT INTO omics_clinical.storage_reconciliation_finding (
        reconciliation_id, location_id, finding_kind,
        event_at_utc, detail_code
      ) VALUES (
        v_rec_id, v_src.location_id, 'missing_log_window',
        COALESCE(v_src.last_ingested_at_utc, v_src.created_at_utc), 'provider_log_window_missing'
      );
    END IF;
  END LOOP;

  IF v_unmatched > 0 OR v_expired > 0 OR v_missing > 0 OR v_unused > 0 THEN
    v_status := 'FINDINGS_DETECTED';
  END IF;

  UPDATE omics_clinical.storage_reconciliation
  SET matched_count = v_matched,
      unmatched_provider_count = v_unmatched,
      expired_grant_access_count = v_expired,
      missing_log_window_count = v_missing,
      unused_grant_count = v_unused,
      logged_location_count = v_logged_locs,
      unlogged_location_count = v_unlogged_locs,
      status = v_status
  WHERE id = v_rec_id;

  SELECT c."ID" INTO v_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StorageReconciliation' LIMIT 1;
  IF v_cls IS NOT NULL THEN
    v_doc := jsonb_build_object(
      'window_start_utc', to_char(p_window_start_utc, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
      'window_end_utc', to_char(p_window_end_utc, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
      'matched_count', v_matched,
      'unmatched_provider_count', v_unmatched,
      'expired_grant_access_count', v_expired,
      'missing_log_window_count', v_missing,
      'unused_grant_count', v_unused,
      'logged_location_count', v_logged_locs,
      'unlogged_location_count', v_unlogged_locs,
      'status', v_status,
      'incident_obj_id', NULL,
      'ran_at_utc', to_char(v_now, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
    );
    v_meta_obj_id := "Meta".sp_obj_insert(v_cls, v_doc);
    UPDATE omics_clinical.storage_reconciliation SET meta_obj_id = v_meta_obj_id WHERE id = v_rec_id;
  END IF;

  IF (v_unmatched > 0 OR v_expired > 0 OR v_missing > 0)
     AND NULLIF(btrim(COALESCE(p_session_token, '')), '') IS NOT NULL THEN
    SELECT * INTO v_esc
    FROM omics_clinical.sp_storage_reconciliation_escalate(v_rec_id, p_session_token)
    LIMIT 1;
    v_status := 'ESCALATED';
    v_inc_id := v_esc.incident_obj_id;
  END IF;

  RETURN QUERY SELECT
    v_rec_id, v_matched, v_unmatched, v_expired, v_missing, v_unused,
    v_logged_locs, v_unlogged_locs, v_status, v_inc_id;
END;
$$;

-- ---------------------------------------------------------------------------
-- 9. S9 SQL helpers & Meta methods: ScanMetadata & ResultsIntake.Rescan
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.fn_scan_tier2_text_for_phi(
  p_text text
)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  v_t text := COALESCE(p_text, '');
BEGIN
  IF btrim(v_t) = '' THEN
    RETURN NULL;
  END IF;

  -- Email address
  IF v_t ~ '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}' THEN
    RETURN 'phi_email';
  END IF;

  -- SSN (dashed)
  IF v_t ~ '(^|[^0-9])[0-9]{3}-[0-9]{2}-[0-9]{4}([^0-9]|$)' THEN
    RETURN 'phi_ssn';
  END IF;

  -- Phone number
  IF v_t ~ '(^|[^0-9])(\+?1[-.\s]?)?\(?[0-9]{3}\)?[-.\s][0-9]{3}[-.\s][0-9]{4}([^0-9]|$)' THEN
    RETURN 'phi_phone';
  END IF;

  -- Full dates: ISO YYYY-MM-DD, US MM/DD/YYYY, DMY DD/MM/YYYY, Month DD YYYY
  IF v_t ~ '(^|[^0-9])(19[0-9]{2}|20[0-9]{2})[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12][0-9]|3[01])([^0-9]|$)'
     OR v_t ~ '(^|[^0-9])(0?[1-9]|1[0-2])[-/.](0?[1-9]|[12][0-9]|3[01])[-/.](19[0-9]{2}|20[0-9]{2})([^0-9]|$)'
     OR v_t ~ '(^|[^0-9])(0?[1-9]|[12][0-9]|3[01])[-/.](0?[1-9]|1[0-2])[-/.](19[0-9]{2}|20[0-9]{2})([^0-9]|$)'
     OR v_t ~* '(^|[^A-Za-z])(jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|jun(e)?|jul(y)?|aug(ust)?|sep(t|tember)?|oct(ober)?|nov(ember)?|dec(ember)?)[\s,./-]+[0-3]?[0-9]([\s,./-]+(19|20)?[0-9]{2})?([^0-9]|$)' THEN
    RETURN 'phi_full_date';
  END IF;

  -- Compact 8-digit date token YYYYMMDD
  IF v_t ~ '(^|[^0-9a-fA-F])(19[0-9]{2}|20[0-9]{2})(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])([^0-9a-fA-F]|$)' THEN
    RETURN 'phi_full_date';
  END IF;

  -- MRN prefix
  IF v_t ~* '(^|[^A-Za-z0-9])mrn[-_:\s]*[0-9]{4,}([^0-9]|$)' THEN
    RETURN 'phi_mrn';
  END IF;

  -- Personal name patterns: title + name, "Last, First", or "First Last" / "First_Last"
  IF v_t ~* '(^|[^A-Za-z])(mr|mrs|ms|miss|dr|prof)\.?\s+[A-Z][a-z]{1,24}([^A-Za-z]|$)' THEN
    RETURN 'phi_personal_name';
  END IF;

  IF v_t ~ '(^|[^A-Za-z])[A-Z][a-z]{1,24},\s*[A-Z][a-z]{1,24}([^A-Za-z]|$)' THEN
    RETURN 'phi_personal_name';
  END IF;

  IF v_t ~ '(^|[^A-Za-z0-9])[A-Z][a-z]{1,24}[\s_-][A-Z][a-z]{1,24}([^A-Za-z0-9]|$)'
     AND v_t !~* '(^|[^A-Za-z])(North|South|East|West|United|New|Sample|Study|File|Format|Content|Manifest|Matrix|Methylation|Genome|Align|Quality|Control|Status|Result|Active|Verified|Unknown|Prostate|Breast|Lung|Colon|Cancer|Healthy|Normal|Tumor|Blood|Plasma|Tissue|Non-US|Northeast|Midwest)[\s_-][A-Za-z]+' THEN
    RETURN 'phi_personal_name';
  END IF;

  RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_stored_object_scan_metadata(
  p_session_token text,
  p_stored_object_id bigint DEFAULT NULL,
  p_provider_metadata jsonb DEFAULT NULL,
  p_manifest_text text DEFAULT NULL,
  p_log_text text DEFAULT NULL,
  p_audit_since_utc timestamptz DEFAULT now() - interval '24 hours',
  p_include_storage_audit boolean DEFAULT true,
  p_scanned_at_utc timestamptz DEFAULT now()
)
RETURNS TABLE (
  hit_count integer,
  rule_hits text[],
  incident_obj_id integer,
  notification_deadline_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_now timestamptz := COALESCE(p_scanned_at_utc, now());
  v_hits integer := 0;
  v_rules text[] := ARRAY[]::text[];
  v_sources text[] := ARRAY[]::text[];
  v_has_audit_hit boolean := false;
  v_obj record;
  v_aud record;
  v_rule text;
  v_kv record;
  v_line text;
  v_line_no integer;
  v_inc_id integer := NULL;
  v_deadline timestamptz := NULL;
  v_uuid_key_re constant text := '^[A-Z0-9][A-Z0-9_-]{1,31}/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.[a-z0-9][a-z0-9._-]{0,31}$';
  v_hit_targets text[] := ARRAY[]::text[];
  v_hit_sources text[] := ARRAY[]::text[];
  v_hit_rules text[] := ARRAY[]::text[];
  v_i integer;
BEGIN
  -- 1. Scan stored_object rows (keys + subject codes).
  FOR v_obj IN
    SELECT s.id, s.object_key, s.subject_code
    FROM omics_clinical.stored_object s
    WHERE s.status <> 'DELETED'
      AND (p_stored_object_id IS NULL OR s.id = p_stored_object_id)
  LOOP
    v_rule := omics_clinical.fn_scan_tier2_text_for_phi(v_obj.object_key);
    IF v_rule IS NULL AND v_obj.object_key !~ v_uuid_key_re THEN
      v_rule := 'invalid_object_key_format';
    END IF;
    IF v_rule IS NOT NULL THEN
      v_hits := v_hits + 1;
      v_hit_sources := array_append(v_hit_sources, 'stored_object_key');
      v_hit_targets := array_append(v_hit_targets, 'stored_object:' || v_obj.id::text);
      v_hit_rules := array_append(v_hit_rules, v_rule);
    END IF;

    v_rule := omics_clinical.fn_check_identifier_code(v_obj.subject_code, 'patient_code', NULL);
    IF v_rule IS NULL THEN
      v_rule := omics_clinical.fn_scan_tier2_text_for_phi(v_obj.subject_code);
    END IF;
    IF v_rule IS NOT NULL THEN
      v_hits := v_hits + 1;
      v_hit_sources := array_append(v_hit_sources, 'stored_object_subject_code');
      v_hit_targets := array_append(v_hit_targets, 'stored_object:' || v_obj.id::text);
      v_hit_rules := array_append(v_hit_rules, v_rule);
    END IF;
  END LOOP;

  -- 2. Scan provider metadata (must conform to O8 closed allow-list: content-sha256, format-version).
  IF p_provider_metadata IS NOT NULL AND jsonb_typeof(p_provider_metadata) = 'object' THEN
    FOR v_kv IN SELECT key, value FROM jsonb_each_text(p_provider_metadata)
    LOOP
      IF lower(v_kv.key) NOT IN ('content-sha256', 'format-version') THEN
        v_hits := v_hits + 1;
        v_hit_sources := array_append(v_hit_sources, 'provider_metadata');
        v_hit_targets := array_append(v_hit_targets, COALESCE('stored_object:' || p_stored_object_id::text, 'provider_metadata'));
        v_hit_rules := array_append(v_hit_rules, 'disallowed_provider_metadata_key');
      END IF;
      v_rule := omics_clinical.fn_scan_tier2_text_for_phi(v_kv.value);
      IF v_rule IS NOT NULL THEN
        v_hits := v_hits + 1;
        v_hit_sources := array_append(v_hit_sources, 'provider_metadata');
        v_hit_targets := array_append(v_hit_targets, COALESCE('stored_object:' || p_stored_object_id::text, 'provider_metadata'));
        v_hit_rules := array_append(v_hit_rules, v_rule);
      END IF;
    END LOOP;
  END IF;

  -- 3. Scan manifest text lines.
  IF p_manifest_text IS NOT NULL AND btrim(p_manifest_text) <> '' THEN
    v_line_no := 0;
    FOR v_line IN SELECT unnest(string_to_array(p_manifest_text, E'\n'))
    LOOP
      v_line_no := v_line_no + 1;
      v_rule := omics_clinical.fn_scan_tier2_text_for_phi(v_line);
      IF v_rule IS NOT NULL THEN
        v_hits := v_hits + 1;
        v_hit_sources := array_append(v_hit_sources, 'manifest');
        v_hit_targets := array_append(v_hit_targets, 'manifest:line:' || v_line_no::text);
        v_hit_rules := array_append(v_hit_rules, v_rule);
      END IF;
    END LOOP;
  END IF;

  -- 4. Scan log file text lines.
  IF p_log_text IS NOT NULL AND btrim(p_log_text) <> '' THEN
    v_line_no := 0;
    FOR v_line IN SELECT unnest(string_to_array(p_log_text, E'\n'))
    LOOP
      v_line_no := v_line_no + 1;
      v_rule := omics_clinical.fn_scan_tier2_text_for_phi(v_line);
      IF v_rule IS NOT NULL THEN
        v_hits := v_hits + 1;
        v_hit_sources := array_append(v_hit_sources, 'log_file');
        v_hit_targets := array_append(v_hit_targets, 'log_file:line:' || v_line_no::text);
        v_hit_rules := array_append(v_hit_rules, v_rule);
      END IF;
    END LOOP;
  END IF;

  -- 5. Scan keys in portal.storage_access_audit.
  IF COALESCE(p_include_storage_audit, true) THEN
    FOR v_aud IN
      SELECT a.audit_id, a.object_key
      FROM portal.storage_access_audit a
      WHERE a.operation NOT IN ('credential_issue', 'data_key_issue', 'data_key_release')
        AND (p_audit_since_utc IS NULL OR a.recorded_at_utc >= p_audit_since_utc)
    LOOP
      v_rule := omics_clinical.fn_scan_tier2_text_for_phi(v_aud.object_key);
      IF v_rule IS NULL AND v_aud.object_key !~ v_uuid_key_re THEN
        v_rule := 'invalid_object_key_format';
      END IF;
      IF v_rule IS NOT NULL THEN
        v_hits := v_hits + 1;
        v_has_audit_hit := true;
        v_hit_sources := array_append(v_hit_sources, 'storage_access_audit_key');
        v_hit_targets := array_append(v_hit_targets, 'storage_access_audit:' || v_aud.audit_id::text);
        v_hit_rules := array_append(v_hit_rules, v_rule);
      END IF;
    END LOOP;
  END IF;

  IF v_hits = 0 THEN
    RETURN QUERY SELECT 0, ARRAY[]::text[], NULL::integer, NULL::timestamptz;
    RETURN;
  END IF;

  IF NULLIF(btrim(COALESCE(p_session_token, '')), '') IS NULL THEN
    RAISE EXCEPTION 'security_admin_session_required_to_open_scan_incident'
      USING ERRCODE = '42501';
  END IF;

  SELECT ARRAY(SELECT DISTINCT r FROM unnest(v_hit_rules) AS r ORDER BY r) INTO v_rules;
  SELECT ARRAY(SELECT DISTINCT s FROM unnest(v_hit_sources) AS s ORDER BY s) INTO v_sources;

  SELECT inc.incident_obj_id, inc.notification_deadline_utc
  INTO v_inc_id, v_deadline
  FROM portal.sp_session_incident_open(
    p_session_token,
    'Tier-2 storage metadata content scan hit',
    'data_exposure',
    'high',
    v_now,
    ARRAY['omics/StoredObject'],
    v_hits,
    format(
      'Tier-2 metadata/key scan detected %s violation(s) across sources=%s rules=%s',
      v_hits, array_to_string(v_sources, ','), array_to_string(v_rules, ',')
    ),
    false
  ) AS inc;

  IF v_has_audit_hit THEN
    PERFORM portal.sp_session_incident_attach_evidence(
      p_session_token,
      v_inc_id,
      COALESCE(p_audit_since_utc, v_now - interval '24 hours'),
      v_now,
      NULL,
      'omics/StoredObject',
      NULL
    );
  END IF;

  FOR v_i IN 1..array_length(v_hit_rules, 1)
  LOOP
    INSERT INTO omics_clinical.tier2_content_scan_ledger (
      scan_kind, target_source, target_ref, rule_hit, incident_obj_id, scanned_at_utc
    ) VALUES (
      'stored_object_metadata', v_hit_sources[v_i], v_hit_targets[v_i], v_hit_rules[v_i], v_inc_id, v_now
    );
  END LOOP;

  RETURN QUERY SELECT v_hits, v_rules, v_inc_id, v_deadline;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_results_intake_rescan(
  p_session_token text,
  p_study_id integer DEFAULT NULL,
  p_scanned_at_utc timestamptz DEFAULT now()
)
RETURNS TABLE (
  scanned_rows integer,
  hit_count integer,
  rule_hits text[],
  incident_obj_id integer,
  notification_deadline_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_now timestamptz := COALESCE(p_scanned_at_utc, now());
  v_scanned integer := 0;
  v_hits integer := 0;
  v_row record;
  v_kv record;
  v_rule text;
  v_hit_targets text[] := ARRAY[]::text[];
  v_hit_rules text[] := ARRAY[]::text[];
  v_rules text[] := ARRAY[]::text[];
  v_inc_id integer := NULL;
  v_deadline timestamptz := NULL;
  v_i integer;
BEGIN
  FOR v_row IN
    SELECT r.*
    FROM omics_clinical.results_clinical_record r
    WHERE p_study_id IS NULL OR r.study_id = p_study_id
    ORDER BY r.id
  LOOP
    v_scanned := v_scanned + 1;

    -- Check subject_code and sample_code against O22 and PHI deny-patterns.
    v_rule := omics_clinical.fn_check_identifier_code(v_row.subject_code, 'patient_code', NULL);
    IF v_rule IS NULL THEN
      v_rule := omics_clinical.fn_scan_tier2_text_for_phi(v_row.subject_code);
    END IF;
    IF v_rule IS NOT NULL THEN
      v_hits := v_hits + 1;
      v_hit_targets := array_append(v_hit_targets, 'results_clinical_record:' || v_row.id::text || ':subject_code');
      v_hit_rules := array_append(v_hit_rules, v_rule);
    END IF;

    v_rule := omics_clinical.fn_check_identifier_code(v_row.sample_code, 'sample_code', NULL);
    IF v_rule IS NULL THEN
      v_rule := omics_clinical.fn_scan_tier2_text_for_phi(v_row.sample_code);
    END IF;
    IF v_rule IS NOT NULL THEN
      v_hits := v_hits + 1;
      v_hit_targets := array_append(v_hit_targets, 'results_clinical_record:' || v_row.id::text || ':sample_code');
      v_hit_rules := array_append(v_hit_rules, v_rule);
    END IF;

    -- Check Safe Harbor numeric bounds.
    IF v_row.age_at_collection IS NOT NULL AND (v_row.age_at_collection < 0 OR v_row.age_at_collection > 90) THEN
      v_hits := v_hits + 1;
      v_hit_targets := array_append(v_hit_targets, 'results_clinical_record:' || v_row.id::text || ':age_at_collection');
      v_hit_rules := array_append(v_hit_rules, 'safe_harbor_age_gt_90');
    END IF;

    IF v_row.collection_year IS NOT NULL AND (v_row.collection_year < 1900 OR v_row.collection_year > 2100) THEN
      v_hits := v_hits + 1;
      v_hit_targets := array_append(v_hit_targets, 'results_clinical_record:' || v_row.id::text || ':collection_year');
      v_hit_rules := array_append(v_hit_rules, 'safe_harbor_invalid_year');
    END IF;

    -- Scan contracted_values keys and values against PHI deny-patterns & field contracts.
    IF v_row.contracted_values IS NOT NULL AND jsonb_typeof(v_row.contracted_values) = 'object' THEN
      FOR v_kv IN SELECT key, value FROM jsonb_each_text(v_row.contracted_values)
      LOOP
        IF EXISTS (
          SELECT 1
          FROM portal."DiseaseFieldContract" dfc
          WHERE dfc."DiseaseID" = v_row.disease_id
            AND dfc."FieldName" = v_kv.key
            AND dfc."SafeHarborCategory" = 'not_allowed'
        ) THEN
          v_hits := v_hits + 1;
          v_hit_targets := array_append(v_hit_targets, 'results_clinical_record:' || v_row.id::text || ':' || v_kv.key);
          v_hit_rules := array_append(v_hit_rules, 'safe_harbor_not_allowed_field');
        END IF;

        v_rule := omics_clinical.fn_scan_tier2_text_for_phi(v_kv.value);
        IF v_rule IS NOT NULL THEN
          v_hits := v_hits + 1;
          v_hit_targets := array_append(v_hit_targets, 'results_clinical_record:' || v_row.id::text || ':' || v_kv.key);
          v_hit_rules := array_append(v_hit_rules, v_rule);
        END IF;
      END LOOP;
    END IF;
  END LOOP;

  IF v_hits = 0 THEN
    RETURN QUERY SELECT v_scanned, 0, ARRAY[]::text[], NULL::integer, NULL::timestamptz;
    RETURN;
  END IF;

  IF NULLIF(btrim(COALESCE(p_session_token, '')), '') IS NULL THEN
    RAISE EXCEPTION 'security_admin_session_required_to_open_rescan_incident'
      USING ERRCODE = '42501';
  END IF;

  SELECT ARRAY(SELECT DISTINCT r FROM unnest(v_hit_rules) AS r ORDER BY r) INTO v_rules;

  SELECT inc.incident_obj_id, inc.notification_deadline_utc
  INTO v_inc_id, v_deadline
  FROM portal.sp_session_incident_open(
    p_session_token,
    'Tier-2 results clinical record rescan hit',
    'data_exposure',
    'high',
    v_now,
    ARRAY['omics/ResultsIntake'],
    v_hits,
    format(
      'Tier-2 results rescan scanned %s row(s) and detected %s violation(s) with rules=%s',
      v_scanned, v_hits, array_to_string(v_rules, ',')
    ),
    false
  ) AS inc;

  FOR v_i IN 1..array_length(v_hit_rules, 1)
  LOOP
    INSERT INTO omics_clinical.tier2_content_scan_ledger (
      scan_kind, target_source, target_ref, rule_hit, incident_obj_id, scanned_at_utc
    ) VALUES (
      'results_intake_rescan', 'results_clinical_record', v_hit_targets[v_i], v_hit_rules[v_i], v_inc_id, v_now
    );
  END LOOP;

  RETURN QUERY SELECT v_scanned, v_hits, v_rules, v_inc_id, v_deadline;
END;
$$;

-- ---------------------------------------------------------------------------
-- 10. S10 SQL Meta methods: StorageRetentionPolicy (Upsert, PurgeExpired, ShredSubject)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.sp_storage_retention_policy_upsert(
  p_policy_code text,
  p_file_kind_code text,
  p_location_id integer,
  p_retention_days integer,
  p_legal_hold boolean DEFAULT false,
  p_legal_hold_reason text DEFAULT NULL,
  p_status text DEFAULT 'ACTIVE'
)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_code text := lower(btrim(COALESCE(p_policy_code, '')));
  v_kind text := lower(btrim(COALESCE(p_file_kind_code, '')));
  v_hold boolean := COALESCE(p_legal_hold, false);
  v_reason text := NULLIF(btrim(COALESCE(p_legal_hold_reason, '')), '');
  v_status text := upper(btrim(COALESCE(p_status, 'ACTIVE')));
  v_id integer;
  v_meta_obj_id integer;
  v_cls integer;
  v_doc jsonb;
BEGIN
  IF v_kind = 'bam' THEN
    RAISE EXCEPTION 'file_kind_not_exportable: BAM retention is governed by O6 local scratch cleanup'
      USING ERRCODE = '23514';
  END IF;

  INSERT INTO omics_clinical.storage_retention_policy (
    policy_code, file_kind_code, location_id, retention_days,
    legal_hold, legal_hold_reason, status, updated_at_utc
  ) VALUES (
    v_code, v_kind, p_location_id, p_retention_days,
    v_hold, v_reason, v_status, now()
  )
  ON CONFLICT (policy_code) DO UPDATE SET
    file_kind_code = EXCLUDED.file_kind_code,
    location_id = EXCLUDED.location_id,
    retention_days = EXCLUDED.retention_days,
    legal_hold = EXCLUDED.legal_hold,
    legal_hold_reason = EXCLUDED.legal_hold_reason,
    status = EXCLUDED.status,
    updated_at_utc = now()
  RETURNING id, meta_obj_id INTO v_id, v_meta_obj_id;

  SELECT c."ID" INTO v_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StorageRetentionPolicy' LIMIT 1;
  IF v_cls IS NOT NULL THEN
    v_doc := jsonb_build_object(
      'policy_code', v_code,
      'file_kind_code', v_kind,
      'location_id', p_location_id,
      'retention_days', p_retention_days,
      'legal_hold', v_hold,
      'legal_hold_reason', v_reason,
      'status', v_status
    );
    IF v_meta_obj_id IS NULL THEN
      v_meta_obj_id := "Meta".sp_obj_insert(v_cls, v_doc);
      UPDATE omics_clinical.storage_retention_policy SET meta_obj_id = v_meta_obj_id WHERE id = v_id;
    ELSE
      PERFORM "Meta".sp_obj_update(v_meta_obj_id, v_doc);
    END IF;
  END IF;

  RETURN v_id;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_storage_retention_purge_expired(
  p_policy_id integer DEFAULT NULL,
  p_as_of_utc timestamptz DEFAULT now(),
  p_actor_user_id integer DEFAULT NULL
)
RETURNS TABLE (
  deleted_count integer,
  deferred_locked_count integer,
  skipped_legal_hold_count integer,
  executed_deferred_count integer
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_now timestamptz := COALESCE(p_as_of_utc, now());
  v_deleted integer := 0;
  v_deferred integer := 0;
  v_skipped_hold integer := 0;
  v_exec_deferred integer := 0;
  v_def record;
  v_pol record;
  v_obj record;
  v_loc record;
BEGIN
  -- 1. Execute any previously deferred deletions whose object lock has now expired (unless under legal hold).
  FOR v_def IN
    SELECT d.*, s.location_id, s.file_kind_code, s.object_key, s.status AS obj_status
    FROM omics_clinical.stored_object_deferred_deletion d
    JOIN omics_clinical.stored_object s ON s.id = d.stored_object_id
    WHERE d.status = 'PENDING_LOCK_EXPIRY'
      AND d.locked_until_utc <= v_now
      AND (p_policy_id IS NULL OR d.policy_id = p_policy_id)
    FOR UPDATE OF d
  LOOP
    IF EXISTS (
      SELECT 1 FROM omics_clinical.storage_retention_policy p
      WHERE p.location_id = v_def.location_id
        AND p.file_kind_code = v_def.file_kind_code
        AND p.status = 'ACTIVE'
        AND p.legal_hold = true
    ) THEN
      v_skipped_hold := v_skipped_hold + 1;
      CONTINUE;
    END IF;

    IF v_def.obj_status <> 'DELETED' THEN
      PERFORM omics_clinical.sp_stored_object_delete(
        v_def.stored_object_id, p_actor_user_id, v_def.reason_code, v_now
      );

      SELECT * INTO v_loc FROM omics_clinical.storage_location l WHERE l.id = v_def.location_id;
      INSERT INTO portal.storage_access_audit (
        actor_kind, actor_user_id, storage_endpoint_name, provider, operation,
        bucket_or_container, object_key, outcome, recorded_at_utc
      ) VALUES (
        'system', p_actor_user_id,
        COALESCE(v_loc.storage_endpoint_name, v_loc.location_code),
        v_loc.kind, 'delete',
        COALESCE(v_loc.bucket_or_share, v_loc.location_code),
        v_def.object_key, 'allowed', v_now
      );
    END IF;

    UPDATE omics_clinical.stored_object_deferred_deletion
    SET status = 'EXECUTED', executed_at_utc = v_now
    WHERE id = v_def.id;

    v_exec_deferred := v_exec_deferred + 1;
  END LOOP;

  -- 2. Evaluate active retention policies for newly expired objects.
  FOR v_pol IN
    SELECT p.*
    FROM omics_clinical.storage_retention_policy p
    WHERE p.status = 'ACTIVE'
      AND (p_policy_id IS NULL OR p.id = p_policy_id)
    ORDER BY p.id
  LOOP
    FOR v_obj IN
      SELECT s.*
      FROM omics_clinical.stored_object s
      WHERE s.location_id = v_pol.location_id
        AND s.file_kind_code = v_pol.file_kind_code
        AND s.status <> 'DELETED'
        AND s.registered_at_utc + make_interval(days => v_pol.retention_days) <= v_now
      ORDER BY s.id
    LOOP
      IF v_pol.legal_hold THEN
        v_skipped_hold := v_skipped_hold + 1;
        CONTINUE;
      END IF;

      IF v_obj.locked_until_utc IS NOT NULL AND v_obj.locked_until_utc > v_now THEN
        INSERT INTO omics_clinical.stored_object_deferred_deletion (
          stored_object_id, policy_id, subject_code, reason_code, locked_until_utc, scheduled_at_utc, status
        ) VALUES (
          v_obj.id, v_pol.id, v_obj.subject_code, 'retention_expired', v_obj.locked_until_utc, v_now, 'PENDING_LOCK_EXPIRY'
        )
        ON CONFLICT (stored_object_id) DO UPDATE SET
          policy_id = EXCLUDED.policy_id,
          locked_until_utc = EXCLUDED.locked_until_utc,
          status = 'PENDING_LOCK_EXPIRY';

        v_deferred := v_deferred + 1;
      ELSE
        PERFORM omics_clinical.sp_stored_object_delete(
          v_obj.id, p_actor_user_id, 'retention_expired', v_now
        );

        SELECT * INTO v_loc FROM omics_clinical.storage_location l WHERE l.id = v_obj.location_id;
        INSERT INTO portal.storage_access_audit (
          actor_kind, actor_user_id, storage_endpoint_name, provider, operation,
          bucket_or_container, object_key, outcome, recorded_at_utc
        ) VALUES (
          'system', p_actor_user_id,
          COALESCE(v_loc.storage_endpoint_name, v_loc.location_code),
          v_loc.kind, 'delete',
          COALESCE(v_loc.bucket_or_share, v_loc.location_code),
          v_obj.object_key, 'allowed', v_now
        );

        v_deleted := v_deleted + 1;
      END IF;
    END LOOP;
  END LOOP;

  RETURN QUERY SELECT v_deleted, v_deferred, v_skipped_hold, v_exec_deferred;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_storage_retention_shred_subject(
  p_session_token text,
  p_subject_code text,
  p_reason text DEFAULT 'subject erasure',
  p_as_of_utc timestamptz DEFAULT now(),
  p_platform_policy_obj_id integer DEFAULT NULL
)
RETURNS TABLE (
  deleted_object_count integer,
  deferred_locked_count integer,
  shredded_key_count integer,
  reconciled_delete_count integer
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", "RBAC", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_ctx record;
  v_subject text := NULLIF(btrim(COALESCE(p_subject_code, '')), '');
  v_reason text := COALESCE(NULLIF(btrim(COALESCE(p_reason, '')), ''), 'subject erasure');
  v_now timestamptz := COALESCE(p_as_of_utc, now());
  v_deleted integer := 0;
  v_deferred integer := 0;
  v_shredded_keys integer := 0;
  v_reconciled integer := 0;
  v_obj record;
  v_loc record;
BEGIN
  IF v_subject IS NULL THEN
    RAISE EXCEPTION 'subject_code_required'
      USING ERRCODE = '22023';
  END IF;

  SELECT * INTO v_ctx FROM portal.fn_session_security_admin_require(p_session_token, NULL) LIMIT 1;

  -- Refuse shredding if any active retention policy covering the subject's objects has LegalHold = true.
  IF EXISTS (
    SELECT 1
    FROM omics_clinical.stored_object s
    JOIN omics_clinical.storage_retention_policy p
      ON p.location_id = s.location_id
     AND p.file_kind_code = s.file_kind_code
     AND p.status = 'ACTIVE'
    WHERE s.subject_code = v_subject
      AND s.status <> 'DELETED'
      AND p.legal_hold = true
  ) THEN
    RAISE EXCEPTION 'cannot_shred_subject_under_legal_hold: subject_code=%', v_subject
      USING ERRCODE = '42501';
  END IF;

  -- Destroy per-subject S4 data keys via GoliathApp portal.sp_session_shred_subject (enforces step-up).
  SELECT count(*)::integer INTO v_shredded_keys
  FROM portal.sp_session_shred_subject(
    p_session_token,
    v_subject,
    p_platform_policy_obj_id,
    v_reason
  );

  -- Delete every unlocked StoredObject for the subject; defer locked objects until lock expiry
  -- (their S4 data keys are already destroyed above, making them immediately undecryptable).
  FOR v_obj IN
    SELECT s.*
    FROM omics_clinical.stored_object s
    WHERE s.subject_code = v_subject
      AND s.status <> 'DELETED'
    ORDER BY s.id
  LOOP
    IF v_obj.locked_until_utc IS NOT NULL AND v_obj.locked_until_utc > v_now THEN
      INSERT INTO omics_clinical.stored_object_deferred_deletion (
        stored_object_id, subject_code, reason_code, locked_until_utc, scheduled_at_utc, status
      ) VALUES (
        v_obj.id, v_subject, 'subject_shred', v_obj.locked_until_utc, v_now, 'PENDING_LOCK_EXPIRY'
      )
      ON CONFLICT (stored_object_id) DO UPDATE SET
        reason_code = 'subject_shred',
        locked_until_utc = EXCLUDED.locked_until_utc,
        status = 'PENDING_LOCK_EXPIRY';

      v_deferred := v_deferred + 1;
    ELSE
      PERFORM omics_clinical.sp_stored_object_delete(
        v_obj.id, v_ctx.user_id, 'subject_shred', v_now
      );

      SELECT * INTO v_loc FROM omics_clinical.storage_location l WHERE l.id = v_obj.location_id;
      INSERT INTO portal.storage_access_audit (
        actor_kind, actor_user_id, session_id, storage_endpoint_name, provider, operation,
        bucket_or_container, object_key, outcome, recorded_at_utc
      ) VALUES (
        'system', v_ctx.user_id, v_ctx.session_id,
        COALESCE(v_loc.storage_endpoint_name, v_loc.location_code),
        v_loc.kind, 'delete',
        COALESCE(v_loc.bucket_or_share, v_loc.location_code),
        v_obj.object_key, 'allowed', v_now
      );

      v_deleted := v_deleted + 1;
    END IF;
  END LOOP;

  -- Count deletes for this subject already matched by provider delete logs.
  SELECT count(DISTINCT s.id)::integer INTO v_reconciled
  FROM omics_clinical.stored_object s
  JOIN omics_clinical.provider_access_log pal
    ON pal.location_id = s.location_id
   AND pal.object_key = s.object_key
   AND pal.operation = 'delete'
  WHERE s.subject_code = v_subject
    AND s.status = 'DELETED';

  RETURN QUERY SELECT v_deleted, v_deferred, v_shredded_keys, v_reconciled;
END;
$$;
