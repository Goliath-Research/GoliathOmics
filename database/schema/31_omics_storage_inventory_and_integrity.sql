-- 31_omics_storage_inventory_and_integrity.sql
--
-- HIPAA Phase E-1:
--   * S1: Storage inventory as Meta (omics/StorageVendor, omics/StorageLocation) with
--         vendor BAA status tracking, per-location capability flags, GoliathApp
--         cfg.credential references, and DB/method constraint refusing any Tier-1
--         location whose vendor BAA status is not 'signed'.
--   * S5: Integrity and immutability (omics/StoredObject) with UUID object keys,
--         plaintext + ciphertext SHA-256 digests, S4 data_key_id provenance,
--         object lock retention (locked_until_utc), append-only lifecycle ledger
--         (omics_clinical.stored_object_event), and SQL methods Register, Verify
--         (opening a platform/SecurityIncident candidate via
--         portal.sp_session_incident_open on mismatch), and Delete (refusing
--         deletion while locked).
--
-- All timestamps are UTC timestamptz (*_at_utc / *_until_utc).
-- Idempotent: safe to re-run after files 01-30.

SET client_min_messages = warning;

CREATE SCHEMA IF NOT EXISTS omics_clinical;

-- ---------------------------------------------------------------------------
-- 1. Meta classes: omics/StorageVendor, omics/StorageLocation, omics/StoredObject
-- ---------------------------------------------------------------------------
DO $register_s1_s5_classes$
DECLARE
  v_parent_entity integer;
  v_vendor_cls integer;
  v_loc_cls integer;
  v_obj_cls integer;
BEGIN
  PERFORM set_config('goliath.meta_defer_view_refresh', 'on', true);
  SELECT c."ID" INTO v_parent_entity FROM "Meta"."Classes" c WHERE c."Name" = 'platform/Entity' LIMIT 1;

  IF v_parent_entity IS NOT NULL THEN
    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/StorageVendor', v_parent_entity, 'OmicsStorageVendor'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StorageVendor');

    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/StorageLocation', v_parent_entity, 'OmicsStorageLocation'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StorageLocation');

    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/StoredObject', v_parent_entity, 'OmicsStoredObject'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StoredObject');
  END IF;

  -- omics/StorageVendor (S1)
  SELECT c."ID" INTO v_vendor_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StorageVendor' LIMIT 1;
  IF v_vendor_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_vendor_cls, 'vendor_code', 'omics/meta/storage_vendor_code', 'string',
      '{"type": "string", "pattern": "^[a-z0-9][a-z0-9._-]{1,63}$"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_vendor_cls, 'display_name', 'omics/meta/storage_vendor_display_name', 'string',
      '{"type": "string", "minLength": 1, "maxLength": 128}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_vendor_cls, 'baa_status', 'omics/meta/baa_status', 'string',
      '{"type": "string", "enum": ["signed", "available_not_signed", "available_conditional", "unavailable", "unverified"]}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_vendor_cls, 'baa_checked_at_utc', 'omics/meta/datetime', 'datetime',
      '{"type": "string", "format": "date-time"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_vendor_cls, 'evidence_document_sha256', 'omics/meta/sha256_hex_nullable', 'string',
      '{"type": ["string", "null"], "pattern": "^[0-9a-f]{64}$"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_vendor_cls, 'notes', 'omics/meta/storage_vendor_notes', 'string',
      '{"type": ["string", "null"], "maxLength": 1000}'::jsonb, false
    );

    INSERT INTO "Meta"."Methods" (
      "ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract"
    )
    SELECT
      v_vendor_cls,
      'Upsert',
      'Create or update an omics/StorageVendor record with BAA status and evidence SHA-256 (blocks downgrading a signed BAA referenced by a Tier-1 location)',
      'sql',
      'omics_clinical.sp_storage_vendor_upsert',
      false
    WHERE NOT EXISTS (
      SELECT 1 FROM "Meta"."Methods" m WHERE m."ClassID" = v_vendor_cls AND m."Name" = 'Upsert'
    );
  END IF;

  -- omics/StorageLocation (S1)
  SELECT c."ID" INTO v_loc_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StorageLocation' LIMIT 1;
  IF v_loc_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'location_code', 'omics/meta/storage_location_code', 'string',
      '{"type": "string", "pattern": "^[a-z0-9][a-z0-9._-]{1,63}$"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'display_name', 'omics/meta/storage_location_display_name', 'string',
      '{"type": "string", "minLength": 1, "maxLength": 128}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'vendor_id', 'omics/ref/storage_vendor', 'int',
      '{"type": "integer", "x-goliath-relation": {"entity": "omics.storage_vendor", "class": "omics/StorageVendor", "key": "id"}}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'kind', 'omics/meta/storage_location_kind', 'string',
      '{"type": "string", "enum": ["s3_compatible", "azure_blob", "network_volume", "container_disk", "partner_storage"]}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'tier', 'omics/meta/storage_tier', 'int',
      '{"type": "integer", "enum": [1, 2]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'endpoint', 'omics/meta/storage_endpoint_url', 'string',
      '{"type": ["string", "null"], "maxLength": 512}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'bucket_or_share', 'omics/meta/storage_bucket_or_share', 'string',
      '{"type": ["string", "null"], "maxLength": 128}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'region', 'omics/meta/storage_region', 'string',
      '{"type": ["string", "null"], "maxLength": 64}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'credential_id', 'omics/ref/cfg_credential', 'int',
      '{"type": ["integer", "null"], "x-goliath-relation": {"entity": "cfg.credential", "key": "id"}}'::jsonb,
      false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'credential_name', 'omics/meta/cfg_credential_name', 'string',
      '{"type": ["string", "null"], "maxLength": 128}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'storage_endpoint_name', 'omics/meta/cfg_storage_endpoint_name', 'string',
      '{"type": ["string", "null"], "maxLength": 128}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'supports_access_logs', 'omics/meta/bool', 'bool',
      '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'supports_object_lock', 'omics/meta/bool', 'bool',
      '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'supports_scoped_credentials', 'omics/meta/bool', 'bool',
      '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'verified_at_utc', 'omics/meta/datetime_nullable', 'datetime',
      '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_loc_cls, 'status', 'omics/meta/storage_location_status', 'string',
      '{"type": "string", "enum": ["ACTIVE", "DISABLED", "RETIRED"]}'::jsonb, true
    );

    INSERT INTO "Meta"."Methods" (
      "ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract"
    )
    SELECT
      v_loc_cls,
      'Upsert',
      'Create or update an omics/StorageLocation record (refuses Tier-1 locations unless vendor BAA status is signed)',
      'sql',
      'omics_clinical.sp_storage_location_upsert',
      false
    WHERE NOT EXISTS (
      SELECT 1 FROM "Meta"."Methods" m WHERE m."ClassID" = v_loc_cls AND m."Name" = 'Upsert'
    );
  END IF;

  -- omics/StoredObject (S5 + S4 provenance)
  SELECT c."ID" INTO v_obj_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StoredObject' LIMIT 1;
  IF v_obj_cls IS NOT NULL THEN
    UPDATE "Meta"."Classes"
    SET "AuditReads" = true
    WHERE "ID" = v_obj_cls;

    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'location_id', 'omics/ref/storage_location', 'int',
      '{"type": "integer", "x-goliath-relation": {"entity": "omics.storage_location", "class": "omics/StorageLocation", "key": "id"}}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'object_key', 'omics/meta/storage_object_key', 'string',
      '{"type": "string", "pattern": "^[A-Z0-9][A-Z0-9_-]{1,31}/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\\.[a-z0-9][a-z0-9._-]{0,31}$"}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'subject_code', 'omics/meta/subject_code', 'string',
      '{"type": "string", "minLength": 2, "maxLength": 64}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'file_kind_code', 'omics/ref/file_kind', 'string',
      '{"type": "string", "enum": ["fastq", "h5", "qc_json", "manifest", "matrix"], "x-goliath-relation": {"class": "omics/FileKind", "key": "code"}}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'plaintext_sha256', 'omics/meta/sha256_hex', 'string',
      '{"type": "string", "pattern": "^[0-9a-f]{64}$"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'ciphertext_sha256', 'omics/meta/sha256_hex_nullable', 'string',
      '{"type": ["string", "null"], "pattern": "^[0-9a-f]{64}$"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'data_key_id', 'omics/meta/uuid_nullable', 'string',
      '{"type": ["string", "null"], "format": "uuid"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'size_bytes', 'omics/meta/bigint_nonneg', 'int',
      '{"type": "integer", "minimum": 0}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'locked_until_utc', 'omics/meta/datetime_nullable', 'datetime',
      '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'object_lock_mode', 'omics/meta/object_lock_mode', 'string',
      '{"type": "string", "enum": ["NONE", "GOVERNANCE", "COMPLIANCE"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'status', 'omics/meta/stored_object_status', 'string',
      '{"type": "string", "enum": ["ACTIVE", "VERIFIED", "CORRUPTED", "DELETED"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'registered_at_utc', 'omics/meta/datetime', 'datetime',
      '{"type": "string", "format": "date-time"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'last_verified_at_utc', 'omics/meta/datetime_nullable', 'datetime',
      '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'deleted_at_utc', 'omics/meta/datetime_nullable', 'datetime',
      '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'incident_obj_id', 'omics/meta/int_nullable', 'int',
      '{"type": ["integer", "null"]}'::jsonb, false
    );

    INSERT INTO "Meta"."Methods" (
      "ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract"
    )
    SELECT v_obj_cls, m.name, m.descr, 'sql', m.impl_ref, false
    FROM (VALUES
      (
        'Register',
        'Register a stored object with UUID key, subject code, plaintext/ciphertext SHA-256 digests, and retention lock metadata at upload',
        'omics_clinical.sp_stored_object_register'
      ),
      (
        'Verify',
        'Verify observed SHA-256 digest and size on read or schedule; opens a platform/SecurityIncident candidate via portal.sp_session_incident_open on mismatch',
        'omics_clinical.sp_stored_object_verify'
      ),
      (
        'Delete',
        'Mark a stored object deleted once any object lock retention window (locked_until_utc) has expired',
        'omics_clinical.sp_stored_object_delete'
      )
    ) AS m(name, descr, impl_ref)
    WHERE NOT EXISTS (
      SELECT 1 FROM "Meta"."Methods" ex WHERE ex."ClassID" = v_obj_cls AND ex."Name" = m.name
    );
  END IF;

  PERFORM set_config('goliath.meta_defer_view_refresh', 'off', true);
  PERFORM "Meta".sp_backfill_all_class_hierarchies();
END
$register_s1_s5_classes$;

-- ---------------------------------------------------------------------------
-- 2. S1 Backing tables: storage_vendor & storage_location
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.storage_vendor (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  meta_obj_id integer NULL,
  vendor_code varchar(64) NOT NULL UNIQUE
    CHECK (vendor_code ~ '^[a-z0-9][a-z0-9._-]{1,63}$'),
  display_name varchar(128) NOT NULL CHECK (length(btrim(display_name)) BETWEEN 1 AND 128),
  baa_status varchar(32) NOT NULL
    CHECK (baa_status IN ('signed', 'available_not_signed', 'available_conditional', 'unavailable', 'unverified')),
  baa_checked_at_utc timestamptz NOT NULL DEFAULT now(),
  evidence_document_sha256 text NULL
    CHECK (evidence_document_sha256 IS NULL OR evidence_document_sha256 ~ '^[0-9a-f]{64}$'),
  notes text NULL CHECK (notes IS NULL OR length(notes) <= 1000),
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  updated_at_utc timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_storage_vendor_signed_requires_evidence
    CHECK (baa_status <> 'signed' OR evidence_document_sha256 IS NOT NULL)
);

COMMENT ON TABLE omics_clinical.storage_vendor IS
  'HIPAA S1 storage vendor inventory with BAA status, verification timestamp, and evidence document SHA-256.';

REVOKE ALL ON omics_clinical.storage_vendor FROM PUBLIC;

CREATE TABLE IF NOT EXISTS omics_clinical.storage_location (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  meta_obj_id integer NULL,
  location_code varchar(64) NOT NULL UNIQUE
    CHECK (location_code ~ '^[a-z0-9][a-z0-9._-]{1,63}$'),
  display_name varchar(128) NOT NULL CHECK (length(btrim(display_name)) BETWEEN 1 AND 128),
  vendor_id integer NOT NULL REFERENCES omics_clinical.storage_vendor (id) ON DELETE RESTRICT,
  kind varchar(32) NOT NULL
    CHECK (kind IN ('s3_compatible', 'azure_blob', 'network_volume', 'container_disk', 'partner_storage')),
  tier smallint NOT NULL CHECK (tier IN (1, 2)),
  endpoint varchar(512) NULL,
  bucket_or_share varchar(128) NULL,
  region varchar(64) NULL,
  credential_id bigint NULL REFERENCES cfg.credential (id) ON DELETE RESTRICT,
  credential_name varchar(128) NULL,
  storage_endpoint_name varchar(128) NULL,
  supports_access_logs boolean NOT NULL DEFAULT false,
  supports_object_lock boolean NOT NULL DEFAULT false,
  supports_scoped_credentials boolean NOT NULL DEFAULT false,
  verified_at_utc timestamptz NULL,
  status varchar(16) NOT NULL DEFAULT 'ACTIVE'
    CHECK (status IN ('ACTIVE', 'DISABLED', 'RETIRED')),
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  updated_at_utc timestamptz NOT NULL DEFAULT now(),
  -- S2 invariant: network object-store endpoints must use HTTPS (never plaintext http://).
  CONSTRAINT ck_storage_location_https_endpoint CHECK (
    endpoint IS NULL
    OR kind IN ('network_volume', 'container_disk')
    OR endpoint ~ '^https://[^[:space:]]+$'
  )
);

CREATE INDEX IF NOT EXISTS ix_omics_storage_location_vendor_tier
  ON omics_clinical.storage_location (vendor_id, tier, status);

COMMENT ON TABLE omics_clinical.storage_location IS
  'HIPAA S1 storage location inventory. Tier-1 locations require a vendor with baa_status = signed (enforced by DB trigger and Upsert method).';

REVOKE ALL ON omics_clinical.storage_location FROM PUBLIC;

-- S1 DB invariant: a Tier-1 location whose vendor's BAA status is not 'signed' CANNOT be saved.
CREATE OR REPLACE FUNCTION omics_clinical.fn_storage_location_tier1_baa_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = omics_clinical, pg_catalog, pg_temp
AS $$
DECLARE
  v_baa_status text;
BEGIN
  IF NEW.tier = 1 AND NEW.status <> 'RETIRED' THEN
    SELECT v.baa_status
    INTO v_baa_status
    FROM omics_clinical.storage_vendor v
    WHERE v.id = NEW.vendor_id;

    IF v_baa_status IS DISTINCT FROM 'signed' THEN
      RAISE EXCEPTION
        'tier1_storage_location_requires_signed_baa: location % cannot be saved as Tier 1 because vendor_id=% has baa_status=%',
        NEW.location_code, NEW.vendor_id, COALESCE(v_baa_status, 'missing')
        USING ERRCODE = '23514';
    END IF;
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_storage_location_tier1_baa_guard ON omics_clinical.storage_location;
CREATE TRIGGER trg_storage_location_tier1_baa_guard
  BEFORE INSERT OR UPDATE ON omics_clinical.storage_location
  FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_storage_location_tier1_baa_guard();

-- Prevent downgrading a vendor's BAA status away from 'signed' while an active/disabled Tier-1 location references it.
CREATE OR REPLACE FUNCTION omics_clinical.fn_storage_vendor_baa_downgrade_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = omics_clinical, pg_catalog, pg_temp
AS $$
BEGIN
  IF OLD.baa_status = 'signed' AND NEW.baa_status <> 'signed' THEN
    IF EXISTS (
      SELECT 1
      FROM omics_clinical.storage_location l
      WHERE l.vendor_id = NEW.id
        AND l.tier = 1
        AND l.status <> 'RETIRED'
    ) THEN
      RAISE EXCEPTION
        'tier1_storage_location_requires_signed_baa: cannot change vendor % baa_status from signed to % while referenced by a Tier-1 location',
        NEW.vendor_code, NEW.baa_status
        USING ERRCODE = '23514';
    END IF;
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_storage_vendor_baa_downgrade_guard ON omics_clinical.storage_vendor;
CREATE TRIGGER trg_storage_vendor_baa_downgrade_guard
  BEFORE UPDATE ON omics_clinical.storage_vendor
  FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_storage_vendor_baa_downgrade_guard();

-- ---------------------------------------------------------------------------
-- 3. S5 Backing table: stored_object & append-only stored_object_event ledger
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.stored_object (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  meta_obj_id integer NULL,
  location_id integer NOT NULL REFERENCES omics_clinical.storage_location (id) ON DELETE RESTRICT,
  object_key varchar(128) NOT NULL
    CHECK (
      object_key ~ '^[A-Z0-9][A-Z0-9_-]{1,31}/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.[a-z0-9][a-z0-9._-]{0,31}$'
    ),
  subject_code varchar(64) NOT NULL CHECK (length(btrim(subject_code)) BETWEEN 2 AND 64),
  file_kind_code varchar(32) NOT NULL
    REFERENCES omics_clinical.file_kind (code) ON DELETE RESTRICT
    CHECK (file_kind_code <> 'bam'),
  plaintext_sha256 text NOT NULL CHECK (plaintext_sha256 ~ '^[0-9a-f]{64}$'),
  ciphertext_sha256 text NULL CHECK (ciphertext_sha256 IS NULL OR ciphertext_sha256 ~ '^[0-9a-f]{64}$'),
  data_key_id uuid NULL,
  size_bytes bigint NOT NULL CHECK (size_bytes >= 0),
  locked_until_utc timestamptz NULL,
  object_lock_mode varchar(16) NOT NULL DEFAULT 'NONE'
    CHECK (object_lock_mode IN ('NONE', 'GOVERNANCE', 'COMPLIANCE')),
  status varchar(16) NOT NULL DEFAULT 'ACTIVE'
    CHECK (status IN ('ACTIVE', 'VERIFIED', 'CORRUPTED', 'DELETED')),
  registered_at_utc timestamptz NOT NULL DEFAULT now(),
  last_verified_at_utc timestamptz NULL,
  deleted_at_utc timestamptz NULL,
  incident_obj_id integer NULL,
  CONSTRAINT uq_omics_stored_object_location_key UNIQUE (location_id, object_key)
);

CREATE INDEX IF NOT EXISTS ix_omics_stored_object_subject
  ON omics_clinical.stored_object (subject_code, status);
CREATE INDEX IF NOT EXISTS ix_omics_stored_object_status_verify
  ON omics_clinical.stored_object (status, last_verified_at_utc NULLS FIRST);

COMMENT ON TABLE omics_clinical.stored_object IS
  'HIPAA S5/S4 stored object registry: UUID keys, plaintext + ciphertext SHA-256 digests, S4 data_key_id, object lock retention, and verification status.';

REVOKE ALL ON omics_clinical.stored_object FROM PUBLIC;

-- Append-only event ledger for omics/StoredObject lifecycle (M8)
CREATE TABLE IF NOT EXISTS omics_clinical.stored_object_event (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  stored_object_id bigint NOT NULL REFERENCES omics_clinical.stored_object (id) ON DELETE RESTRICT,
  event_kind varchar(24) NOT NULL
    CHECK (event_kind IN ('registered', 'verified_ok', 'verify_failed', 'deleted')),
  observed_plaintext_sha256 text NULL CHECK (observed_plaintext_sha256 IS NULL OR observed_plaintext_sha256 ~ '^[0-9a-f]{64}$'),
  observed_ciphertext_sha256 text NULL CHECK (observed_ciphertext_sha256 IS NULL OR observed_ciphertext_sha256 ~ '^[0-9a-f]{64}$'),
  observed_size_bytes bigint NULL CHECK (observed_size_bytes IS NULL OR observed_size_bytes >= 0),
  incident_obj_id integer NULL,
  actor_user_id integer NULL,
  reason_code varchar(64) NOT NULL DEFAULT 'ok',
  recorded_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_omics_stored_object_event_obj
  ON omics_clinical.stored_object_event (stored_object_id, recorded_at_utc DESC);

COMMENT ON TABLE omics_clinical.stored_object_event IS
  'Append-only M8 integrity & lifecycle ledger for omics/StoredObject (S5).';

REVOKE ALL ON omics_clinical.stored_object_event FROM PUBLIC;

CREATE OR REPLACE FUNCTION omics_clinical.fn_stored_object_event_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  RAISE EXCEPTION 'omics_clinical.stored_object_event is append-only'
    USING ERRCODE = 'insufficient_privilege';
END;
$$;

DO $register_stored_object_ledger$
BEGIN
  IF to_regprocedure('portal.sp_ledger_register(text,regclass,text,text,text[])') IS NOT NULL THEN
    DROP TRIGGER IF EXISTS trg_stored_object_event_guard ON omics_clinical.stored_object_event;
    DROP TRIGGER IF EXISTS trg_stored_object_event_no_truncate ON omics_clinical.stored_object_event;
    PERFORM portal.sp_ledger_register(
      'omics_clinical.stored_object_event',
      'omics_clinical.stored_object_event'::regclass,
      'id',
      'GoliathOmics S5 stored-object integrity and lifecycle ledger (M8)'
    );
  ELSE
    CREATE OR REPLACE TRIGGER trg_stored_object_event_guard
      BEFORE UPDATE OR DELETE ON omics_clinical.stored_object_event
      FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_stored_object_event_guard();
    CREATE OR REPLACE TRIGGER trg_stored_object_event_no_truncate
      BEFORE TRUNCATE ON omics_clinical.stored_object_event
      FOR EACH STATEMENT EXECUTE FUNCTION omics_clinical.fn_stored_object_event_guard();
  END IF;
END
$register_stored_object_ledger$;

-- ---------------------------------------------------------------------------
-- 4. SQL Meta methods (ImplKind = 'sql')
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.sp_storage_vendor_upsert(
  p_vendor_code text,
  p_display_name text,
  p_baa_status text,
  p_baa_checked_at_utc timestamptz DEFAULT now(),
  p_evidence_document_sha256 text DEFAULT NULL,
  p_notes text DEFAULT NULL
)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_code text := lower(btrim(COALESCE(p_vendor_code, '')));
  v_name text := btrim(COALESCE(p_display_name, ''));
  v_status text := lower(btrim(COALESCE(p_baa_status, '')));
  v_checked timestamptz := COALESCE(p_baa_checked_at_utc, now());
  v_sha text := NULLIF(lower(btrim(COALESCE(p_evidence_document_sha256, ''))), '');
  v_notes text := NULLIF(btrim(COALESCE(p_notes, '')), '');
  v_id integer;
  v_meta_obj_id integer;
  v_cls integer;
  v_doc jsonb;
BEGIN
  IF v_status = 'signed' AND v_sha IS NULL THEN
    RAISE EXCEPTION 'signed_baa_requires_evidence_document_sha256'
      USING ERRCODE = '23514';
  END IF;

  INSERT INTO omics_clinical.storage_vendor (
    vendor_code, display_name, baa_status, baa_checked_at_utc,
    evidence_document_sha256, notes, updated_at_utc
  ) VALUES (
    v_code, v_name, v_status, v_checked, v_sha, v_notes, now()
  )
  ON CONFLICT (vendor_code) DO UPDATE SET
    display_name = EXCLUDED.display_name,
    baa_status = EXCLUDED.baa_status,
    baa_checked_at_utc = EXCLUDED.baa_checked_at_utc,
    evidence_document_sha256 = EXCLUDED.evidence_document_sha256,
    notes = EXCLUDED.notes,
    updated_at_utc = now()
  RETURNING id, meta_obj_id INTO v_id, v_meta_obj_id;

  SELECT c."ID" INTO v_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StorageVendor' LIMIT 1;
  IF v_cls IS NOT NULL THEN
    v_doc := jsonb_build_object(
      'vendor_code', v_code,
      'display_name', v_name,
      'baa_status', v_status,
      'baa_checked_at_utc', to_char(v_checked, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
      'evidence_document_sha256', v_sha,
      'notes', v_notes
    );
    IF v_meta_obj_id IS NULL THEN
      v_meta_obj_id := "Meta".sp_obj_insert(v_cls, v_doc);
      UPDATE omics_clinical.storage_vendor SET meta_obj_id = v_meta_obj_id WHERE id = v_id;
    ELSE
      PERFORM "Meta".sp_obj_update(v_meta_obj_id, v_doc);
    END IF;
  END IF;

  RETURN v_id;
END;
$$;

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
  p_status text DEFAULT 'ACTIVE'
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
  v_baa_status text;
  v_id integer;
  v_meta_obj_id integer;
  v_cls integer;
  v_doc jsonb;
BEGIN
  -- Explicit method-level guard (in addition to DB trigger).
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
    verified_at_utc, status, updated_at_utc
  ) VALUES (
    v_code, v_name, p_vendor_id, v_kind, p_tier, v_endpoint,
    v_bucket, v_region, p_credential_id, v_cred_name, v_ep_name,
    COALESCE(p_supports_access_logs, false),
    COALESCE(p_supports_object_lock, false),
    COALESCE(p_supports_scoped_credentials, false),
    p_verified_at_utc, v_status, now()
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
      'supports_access_logs', COALESCE(p_supports_access_logs, false),
      'supports_object_lock', COALESCE(p_supports_object_lock, false),
      'supports_scoped_credentials', COALESCE(p_supports_scoped_credentials, false),
      'verified_at_utc', CASE WHEN p_verified_at_utc IS NULL THEN NULL ELSE to_char(p_verified_at_utc, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') END,
      'status', v_status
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

CREATE OR REPLACE FUNCTION omics_clinical.sp_stored_object_register(
  p_location_id integer,
  p_object_key text,
  p_subject_code text,
  p_file_kind_code text,
  p_plaintext_sha256 text,
  p_size_bytes bigint,
  p_ciphertext_sha256 text DEFAULT NULL,
  p_data_key_id uuid DEFAULT NULL,
  p_locked_until_utc timestamptz DEFAULT NULL,
  p_object_lock_mode text DEFAULT 'NONE',
  p_actor_user_id integer DEFAULT NULL
)
RETURNS bigint
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_key text := btrim(COALESCE(p_object_key, ''));
  v_subject text := btrim(COALESCE(p_subject_code, ''));
  v_kind text := lower(btrim(COALESCE(p_file_kind_code, '')));
  v_pt_sha text := lower(btrim(COALESCE(p_plaintext_sha256, '')));
  v_ct_sha text := NULLIF(lower(btrim(COALESCE(p_ciphertext_sha256, ''))), '');
  v_lock_mode text := upper(btrim(COALESCE(p_object_lock_mode, 'NONE')));
  v_now timestamptz := now();
  v_code_check record;
  v_loc record;
  v_id bigint;
  v_meta_obj_id integer;
  v_cls integer;
  v_doc jsonb;
BEGIN
  IF v_kind = 'bam' THEN
    RAISE EXCEPTION 'file_kind_not_exportable: BAM files cannot be registered in external storage'
      USING ERRCODE = '23514';
  END IF;

  -- O22: subject_code must pass coded identifier policy (never an identifier).
  IF to_regprocedure('omics_clinical.fn_validate_identifier_code(text,text,integer)') IS NOT NULL THEN
    SELECT * INTO v_code_check
    FROM omics_clinical.fn_validate_identifier_code(v_subject, 'patient_code', NULL)
    LIMIT 1;
    IF NOT COALESCE(v_code_check.valid, false) THEN
      RAISE EXCEPTION 'invalid_subject_code: %', COALESCE(v_code_check.rule_hit, 'invalid_code')
        USING ERRCODE = '22023';
    END IF;
  END IF;

  SELECT * INTO v_loc
  FROM omics_clinical.storage_location l
  WHERE l.id = p_location_id AND l.status = 'ACTIVE';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'storage_location_not_active: location_id=%', p_location_id
      USING ERRCODE = '23503';
  END IF;

  IF p_locked_until_utc IS NOT NULL AND v_lock_mode = 'NONE' THEN
    v_lock_mode := 'GOVERNANCE';
  END IF;

  INSERT INTO omics_clinical.stored_object (
    location_id, object_key, subject_code, file_kind_code,
    plaintext_sha256, ciphertext_sha256, data_key_id, size_bytes,
    locked_until_utc, object_lock_mode, status, registered_at_utc
  ) VALUES (
    p_location_id, v_key, v_subject, v_kind,
    v_pt_sha, v_ct_sha, p_data_key_id, p_size_bytes,
    p_locked_until_utc, v_lock_mode, 'ACTIVE', v_now
  )
  RETURNING id INTO v_id;

  SELECT c."ID" INTO v_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/StoredObject' LIMIT 1;
  IF v_cls IS NOT NULL THEN
    v_doc := jsonb_build_object(
      'location_id', p_location_id,
      'object_key', v_key,
      'subject_code', v_subject,
      'file_kind_code', v_kind,
      'plaintext_sha256', v_pt_sha,
      'ciphertext_sha256', v_ct_sha,
      'data_key_id', CASE WHEN p_data_key_id IS NULL THEN NULL ELSE p_data_key_id::text END,
      'size_bytes', p_size_bytes,
      'locked_until_utc', CASE WHEN p_locked_until_utc IS NULL THEN NULL ELSE to_char(p_locked_until_utc, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') END,
      'object_lock_mode', v_lock_mode,
      'status', 'ACTIVE',
      'registered_at_utc', to_char(v_now, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
      'last_verified_at_utc', NULL,
      'deleted_at_utc', NULL,
      'incident_obj_id', NULL
    );
    v_meta_obj_id := "Meta".sp_obj_insert(v_cls, v_doc);
    UPDATE omics_clinical.stored_object SET meta_obj_id = v_meta_obj_id WHERE id = v_id;
  END IF;

  INSERT INTO omics_clinical.stored_object_event (
    stored_object_id, event_kind, observed_plaintext_sha256,
    observed_ciphertext_sha256, observed_size_bytes, actor_user_id, reason_code, recorded_at_utc
  ) VALUES (
    v_id, 'registered', v_pt_sha, v_ct_sha, p_size_bytes, p_actor_user_id, 'ok', v_now
  );

  RETURN v_id;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_stored_object_verify(
  p_stored_object_id bigint,
  p_observed_plaintext_sha256 text DEFAULT NULL,
  p_observed_ciphertext_sha256 text DEFAULT NULL,
  p_observed_size_bytes bigint DEFAULT NULL,
  p_session_token text DEFAULT NULL,
  p_actor_user_id integer DEFAULT NULL,
  p_verified_at_utc timestamptz DEFAULT now()
)
RETURNS TABLE (
  verified boolean,
  status text,
  reason_code text,
  incident_obj_id integer,
  notification_deadline_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_obj record;
  v_obs_pt text := NULLIF(lower(btrim(COALESCE(p_observed_plaintext_sha256, ''))), '');
  v_obs_ct text := NULLIF(lower(btrim(COALESCE(p_observed_ciphertext_sha256, ''))), '');
  v_now timestamptz := COALESCE(p_verified_at_utc, now());
  v_mismatch_reason text := NULL;
  v_incident_id integer := NULL;
  v_deadline timestamptz := NULL;
  v_new_status text;
  v_risk text;
BEGIN
  SELECT * INTO v_obj
  FROM omics_clinical.stored_object s
  WHERE s.id = p_stored_object_id
  FOR UPDATE;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'stored_object_not_found: id=%', p_stored_object_id
      USING ERRCODE = 'P0002';
  END IF;

  IF v_obj.status = 'DELETED' THEN
    RAISE EXCEPTION 'stored_object_deleted: id=%', p_stored_object_id
      USING ERRCODE = '22023';
  END IF;

  IF v_obs_pt IS NULL AND v_obs_ct IS NULL THEN
    RAISE EXCEPTION 'verify_requires_observed_sha256'
      USING ERRCODE = '22023';
  END IF;

  IF v_obs_pt IS NOT NULL AND v_obs_pt <> v_obj.plaintext_sha256 THEN
    v_mismatch_reason := 'plaintext_sha256_mismatch';
  ELSIF v_obs_ct IS NOT NULL AND (v_obj.ciphertext_sha256 IS NULL OR v_obs_ct <> v_obj.ciphertext_sha256) THEN
    v_mismatch_reason := 'ciphertext_sha256_mismatch';
  ELSIF p_observed_size_bytes IS NOT NULL AND p_observed_size_bytes <> v_obj.size_bytes THEN
    v_mismatch_reason := 'size_bytes_mismatch';
  END IF;

  IF v_mismatch_reason IS NULL THEN
    v_new_status := 'VERIFIED';
    UPDATE omics_clinical.stored_object
    SET status = v_new_status,
        last_verified_at_utc = v_now
    WHERE id = v_obj.id;

    IF v_obj.meta_obj_id IS NOT NULL THEN
      PERFORM "Meta".sp_obj_update(
        v_obj.meta_obj_id,
        "Meta".fn_merged_obj_document(v_obj.meta_obj_id) || jsonb_build_object(
          'status', v_new_status,
          'last_verified_at_utc', to_char(v_now, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
        )
      );
    END IF;

    INSERT INTO omics_clinical.stored_object_event (
      stored_object_id, event_kind, observed_plaintext_sha256,
      observed_ciphertext_sha256, observed_size_bytes, actor_user_id, reason_code, recorded_at_utc
    ) VALUES (
      v_obj.id, 'verified_ok', v_obs_pt, v_obs_ct, p_observed_size_bytes, p_actor_user_id, 'ok', v_now
    );

    RETURN QUERY SELECT true, v_new_status, 'ok'::text, NULL::integer, NULL::timestamptz;
    RETURN;
  END IF;

  -- Integrity failure: open a platform/SecurityIncident candidate via portal.sp_session_incident_open.
  IF NULLIF(btrim(COALESCE(p_session_token, '')), '') IS NULL THEN
    RAISE EXCEPTION 'security_admin_session_required_to_open_integrity_incident'
      USING ERRCODE = '42501';
  END IF;

  v_risk := format(
    'Stored object integrity mismatch (%s) for key=%s location_id=%s stored_object_id=%s',
    v_mismatch_reason, v_obj.object_key, v_obj.location_id, v_obj.id
  );

  SELECT inc.incident_obj_id, inc.notification_deadline_utc
  INTO v_incident_id, v_deadline
  FROM portal.sp_session_incident_open(
    p_session_token,
    'Stored object integrity mismatch: ' || v_obj.object_key,
    'policy_violation',
    'high',
    v_now,
    ARRAY['omics/StoredObject'],
    1,
    v_risk,
    false
  ) AS inc;

  v_new_status := 'CORRUPTED';
  UPDATE omics_clinical.stored_object
  SET status = v_new_status,
      last_verified_at_utc = v_now,
      incident_obj_id = v_incident_id
  WHERE id = v_obj.id;

  IF v_obj.meta_obj_id IS NOT NULL THEN
    PERFORM "Meta".sp_obj_update(
      v_obj.meta_obj_id,
      "Meta".fn_merged_obj_document(v_obj.meta_obj_id) || jsonb_build_object(
        'status', v_new_status,
        'last_verified_at_utc', to_char(v_now, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'incident_obj_id', v_incident_id
      )
    );
  END IF;

  INSERT INTO omics_clinical.stored_object_event (
    stored_object_id, event_kind, observed_plaintext_sha256,
    observed_ciphertext_sha256, observed_size_bytes, incident_obj_id,
    actor_user_id, reason_code, recorded_at_utc
  ) VALUES (
    v_obj.id, 'verify_failed', v_obs_pt, v_obs_ct, p_observed_size_bytes,
    v_incident_id, p_actor_user_id, v_mismatch_reason, v_now
  );

  RETURN QUERY SELECT false, v_new_status, v_mismatch_reason, v_incident_id, v_deadline;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_stored_object_delete(
  p_stored_object_id bigint,
  p_actor_user_id integer DEFAULT NULL,
  p_reason_code text DEFAULT 'retention_delete',
  p_deleted_at_utc timestamptz DEFAULT now()
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_obj record;
  v_now timestamptz := COALESCE(p_deleted_at_utc, now());
  v_reason text := COALESCE(NULLIF(btrim(p_reason_code), ''), 'retention_delete');
BEGIN
  SELECT * INTO v_obj
  FROM omics_clinical.stored_object s
  WHERE s.id = p_stored_object_id
  FOR UPDATE;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'stored_object_not_found: id=%', p_stored_object_id
      USING ERRCODE = 'P0002';
  END IF;

  IF v_obj.status = 'DELETED' THEN
    RETURN;
  END IF;

  IF v_obj.locked_until_utc IS NOT NULL AND v_obj.locked_until_utc > v_now THEN
    RAISE EXCEPTION
      'stored_object_locked_until_retention_expiry: id=% locked_until_utc=%',
      v_obj.id, to_char(v_obj.locked_until_utc, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
      USING ERRCODE = '42501';
  END IF;

  UPDATE omics_clinical.stored_object
  SET status = 'DELETED',
      deleted_at_utc = v_now
  WHERE id = v_obj.id;

  IF v_obj.meta_obj_id IS NOT NULL THEN
    PERFORM "Meta".sp_obj_update(
      v_obj.meta_obj_id,
      "Meta".fn_merged_obj_document(v_obj.meta_obj_id) || jsonb_build_object(
        'status', 'DELETED',
        'deleted_at_utc', to_char(v_now, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
      )
    );
  END IF;

  INSERT INTO omics_clinical.stored_object_event (
    stored_object_id, event_kind, actor_user_id, reason_code, recorded_at_utc
  ) VALUES (
    v_obj.id, 'deleted', p_actor_user_id, v_reason, v_now
  );
END;
$$;
