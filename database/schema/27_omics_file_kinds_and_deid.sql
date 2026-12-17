-- 27_omics_file_kinds_and_deid.sql
--
-- HIPAA Phase C:
--   * O14: Genomic file kinds (omics/FileKind) and de-identification determination record
--          (omics/DeidentificationDetermination). BAM is never exportable; genomic kinds keep
--          audited reads inside the platform.
--   * O8:  Export/intake batches (omics/ExportBatch, omics/IntakeBatch with Admit) and read-only
--          append-only omics/GateRecord ledger (UUID keys + SHA-256 only, never original filenames).
--   * O15: SNP-overlapping CpG matrix policy (omics/CpgMatrixPolicy with Apply) and matrix
--          policy provenance records.
--
-- All timestamps are UTC timestamptz (*_at_utc). Idempotent: safe to re-run after files 01-26.

SET client_min_messages = warning;

CREATE SCHEMA IF NOT EXISTS omics_clinical;

-- ---------------------------------------------------------------------------
-- 1. Meta classes: O14 (FileKind, DeidentificationDetermination),
--                  O8  (ExportBatch, IntakeBatch, GateRecord),
--                  O15 (CpgMatrixPolicy)
-- ---------------------------------------------------------------------------
DO $register_o14_o8_o15_classes$
DECLARE
  v_parent_entity integer;
  v_parent_doc integer;
  v_parent_batch integer;
  v_fk_cls integer;
  v_det_cls integer;
  v_exp_cls integer;
  v_int_cls integer;
  v_gate_cls integer;
  v_cpg_cls integer;
  v_has_audit_reads boolean;
BEGIN
  PERFORM set_config('goliath.meta_defer_view_refresh', 'on', true);
  SELECT c."ID" INTO v_parent_entity FROM "Meta"."Classes" c WHERE c."Name" = 'platform/Entity' LIMIT 1;
  SELECT c."ID" INTO v_parent_doc FROM "Meta"."Classes" c WHERE c."Name" = 'platform/Document' LIMIT 1;
  SELECT c."ID" INTO v_parent_batch FROM "Meta"."Classes" c WHERE c."Name" = 'platform/Batch' LIMIT 1;

  IF v_parent_entity IS NOT NULL THEN
    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/FileKind', v_parent_entity, 'OmicsFileKind'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/FileKind');

    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/CpgMatrixPolicy', v_parent_entity, 'OmicsCpgMatrixPolicy'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/CpgMatrixPolicy');
  END IF;

  IF COALESCE(v_parent_doc, v_parent_entity) IS NOT NULL THEN
    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/DeidentificationDetermination', COALESCE(v_parent_doc, v_parent_entity), 'OmicsDeidentificationDetermination'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/DeidentificationDetermination');

    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/GateRecord', COALESCE(v_parent_doc, v_parent_entity), 'OmicsGateRecord'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/GateRecord');
  END IF;

  IF COALESCE(v_parent_batch, v_parent_entity) IS NOT NULL THEN
    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/ExportBatch', COALESCE(v_parent_batch, v_parent_entity), 'OmicsExportBatch'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ExportBatch');

    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/IntakeBatch', COALESCE(v_parent_batch, v_parent_entity), 'OmicsIntakeBatch'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/IntakeBatch');
  END IF;

  -- omics/FileKind fields
  SELECT c."ID" INTO v_fk_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/FileKind' LIMIT 1;
  IF v_fk_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_fk_cls, 'code', 'omics/meta/file_kind_code', 'string',
      '{"type": "string", "enum": ["fastq", "bam", "h5", "qc_json", "manifest", "matrix"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_fk_cls, 'display_name', 'omics/meta/file_kind_display_name', 'string',
      '{"type": "string", "maxLength": 64}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_fk_cls, 'is_genomic', 'omics/meta/bool', 'bool', '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_fk_cls, 'exportable', 'omics/meta/bool', 'bool', '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_fk_cls, 'determination_required', 'omics/meta/bool', 'bool', '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_fk_cls, 'audit_reads_required', 'omics/meta/bool', 'bool', '{"type": "boolean"}'::jsonb, true
    );
  END IF;

  -- omics/DeidentificationDetermination fields
  SELECT c."ID" INTO v_det_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/DeidentificationDetermination' LIMIT 1;
  IF v_det_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_det_cls, 'study_id', 'omics/ref/study', 'int',
      '{"type": "integer", "x-goliath-relation": {"class": "omics/Study", "key": "cfg_study_row_id"}}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_det_cls, 'basis', 'omics/meta/deid_basis', 'string',
      '{"type": "string", "enum": ["expert_determination", "safe_harbor"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_det_cls, 'covered_file_kinds', 'omics/meta/covered_file_kinds', 'array',
      '{"type": "array", "items": {"type": "string", "enum": ["fastq", "h5", "qc_json", "manifest", "matrix"]}}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_det_cls, 'conditions', 'omics/meta/determination_conditions', 'string',
      '{"type": "string", "maxLength": 1000}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_det_cls, 'snp_policy_mode', 'omics/meta/snp_policy_mode', 'string',
      '{"type": "string", "enum": ["mask", "flag", "refuse_matrix"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_det_cls, 'snp_reference_version', 'omics/meta/snp_reference_version', 'string',
      '{"type": ["string", "null"], "maxLength": 64}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_det_cls, 'determined_at_utc', 'omics/meta/datetime', 'datetime',
      '{"type": "string", "format": "date-time"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_det_cls, 'review_due_at_utc', 'omics/meta/datetime', 'datetime',
      '{"type": "string", "format": "date-time"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_det_cls, 'document_sha256', 'omics/meta/sha256_hex', 'string',
      '{"type": "string", "pattern": "^[0-9a-f]{64}$"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_det_cls, 'status', 'omics/meta/determination_status', 'string',
      '{"type": "string", "enum": ["active", "expired", "revoked"]}'::jsonb, true
    );
  END IF;

  -- omics/ExportBatch fields
  SELECT c."ID" INTO v_exp_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ExportBatch' LIMIT 1;
  IF v_exp_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_exp_cls, 'study_id', 'omics/ref/study', 'int',
      '{"type": "integer", "x-goliath-relation": {"class": "omics/Study", "key": "cfg_study_row_id"}}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_exp_cls, 'study_code', 'omics/meta/study_code', 'string',
      '{"type": "string", "pattern": "^[A-Z0-9][A-Z0-9_-]{1,31}$"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_exp_cls, 'determination_id', 'omics/ref/deid_determination', 'int',
      '{"type": ["integer", "null"], "x-goliath-relation": {"class": "omics/DeidentificationDetermination", "key": "id"}}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_exp_cls, 'file_count', 'omics/meta/int', 'int', '{"type": "integer"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_exp_cls, 'status', 'omics/meta/export_batch_status', 'string',
      '{"type": "string", "enum": ["prepared", "admitted", "refused"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_exp_cls, 'created_at_utc', 'omics/meta/datetime', 'datetime',
      '{"type": "string", "format": "date-time"}'::jsonb, true
    );
  END IF;

  -- omics/IntakeBatch fields
  SELECT c."ID" INTO v_int_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/IntakeBatch' LIMIT 1;
  IF v_int_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_int_cls, 'study_id', 'omics/ref/study', 'int',
      '{"type": "integer", "x-goliath-relation": {"class": "omics/Study", "key": "cfg_study_row_id"}}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_int_cls, 'study_code', 'omics/meta/study_code', 'string',
      '{"type": "string", "pattern": "^[A-Z0-9][A-Z0-9_-]{1,31}$"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_int_cls, 'file_count', 'omics/meta/int', 'int', '{"type": "integer"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_int_cls, 'status', 'omics/meta/intake_batch_status', 'string',
      '{"type": "string", "enum": ["admitted", "refused"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_int_cls, 'admitted_at_utc', 'omics/meta/datetime', 'datetime',
      '{"type": "string", "format": "date-time"}'::jsonb, true
    );
  END IF;

  -- omics/GateRecord fields
  SELECT c."ID" INTO v_gate_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/GateRecord' LIMIT 1;
  IF v_gate_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_gate_cls, 'study_id', 'omics/ref/study', 'int',
      '{"type": "integer", "x-goliath-relation": {"class": "omics/Study", "key": "cfg_study_row_id"}}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_gate_cls, 'batch_kind', 'omics/meta/gate_batch_kind', 'string',
      '{"type": "string", "enum": ["export", "intake"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_gate_cls, 'object_key', 'omics/meta/uuid_object_key', 'string',
      '{"type": ["string", "null"], "pattern": "^[A-Z0-9][A-Z0-9_-]{1,31}/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\\.[a-z0-9][a-z0-9._-]{0,31}$"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_gate_cls, 'file_kind', 'omics/meta/file_kind_code', 'string',
      '{"type": "string", "enum": ["fastq", "bam", "h5", "qc_json", "manifest", "matrix"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_gate_cls, 'plaintext_sha256', 'omics/meta/sha256_hex', 'string',
      '{"type": "string", "pattern": "^[0-9a-f]{64}$"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_gate_cls, 'ciphertext_sha256', 'omics/meta/sha256_hex_nullable', 'string',
      '{"type": ["string", "null"], "pattern": "^[0-9a-f]{64}$"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_gate_cls, 'decision', 'omics/meta/gate_decision', 'string',
      '{"type": "string", "enum": ["admitted", "refused"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_gate_cls, 'reason_code', 'omics/meta/gate_reason_code', 'string',
      '{"type": "string", "maxLength": 64}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_gate_cls, 'recorded_at_utc', 'omics/meta/datetime', 'datetime',
      '{"type": "string", "format": "date-time"}'::jsonb, true
    );
  END IF;

  -- omics/CpgMatrixPolicy fields (O15)
  SELECT c."ID" INTO v_cpg_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/CpgMatrixPolicy' LIMIT 1;
  IF v_cpg_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cpg_cls, 'study_id', 'omics/ref/study', 'int',
      '{"type": "integer", "x-goliath-relation": {"class": "omics/Study", "key": "cfg_study_row_id"}}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cpg_cls, 'determination_id', 'omics/ref/deid_determination', 'int',
      '{"type": ["integer", "null"], "x-goliath-relation": {"class": "omics/DeidentificationDetermination", "key": "id"}}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cpg_cls, 'genome_build', 'omics/meta/genome_build', 'string',
      '{"type": "string", "enum": ["GRCh38", "GRCh37", "T2T-CHM13"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cpg_cls, 'allow_per_cpg_matrix', 'omics/meta/bool', 'bool', '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cpg_cls, 'snp_action', 'omics/meta/cpg_snp_action', 'string',
      '{"type": "string", "enum": ["mask", "flag", "refuse"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cpg_cls, 'reference_version', 'omics/meta/snp_reference_version', 'string',
      '{"type": "string", "maxLength": 64}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cpg_cls, 'policy_version', 'omics/meta/cpg_policy_version', 'string',
      '{"type": "string", "maxLength": 64}'::jsonb, true
    );
  END IF;

  -- Genomic artifact Meta classes keep audited reads (O14).
  SELECT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'Meta' AND table_name = 'Classes' AND column_name = 'AuditReads'
  ) INTO v_has_audit_reads;

  IF v_has_audit_reads THEN
    UPDATE "Meta"."Classes"
    SET "AuditReads" = true
    WHERE "Name" IN (
      'omics/FileKind',
      'omics/DeidentificationDetermination',
      'omics/ExportBatch',
      'omics/IntakeBatch',
      'omics/GateRecord',
      'omics/CpgMatrixPolicy'
    )
      AND "AuditReads" IS DISTINCT FROM true;
  END IF;

  PERFORM set_config('goliath.meta_defer_view_refresh', 'off', true);
  IF v_parent_entity IS NOT NULL THEN
    PERFORM "Meta".sp_class_regenerate_views(v_parent_entity);
  END IF;
  PERFORM "Meta".sp_backfill_all_class_hierarchies();
END
$register_o14_o8_o15_classes$;

-- ---------------------------------------------------------------------------
-- 2. O14 Backing tables: file_kind catalog & deidentification_determination
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.file_kind (
  code varchar(32) PRIMARY KEY
    CHECK (code IN ('fastq', 'bam', 'h5', 'qc_json', 'manifest', 'matrix')),
  display_name varchar(64) NOT NULL,
  is_genomic boolean NOT NULL,
  exportable boolean NOT NULL,
  determination_required boolean NOT NULL,
  audit_reads_required boolean NOT NULL DEFAULT true,
  updated_at_utc timestamptz NOT NULL DEFAULT now(),
  -- O14 / O6 invariant: BAM is NEVER exportable.
  CONSTRAINT ck_file_kind_bam_never_exportable CHECK (code <> 'bam' OR exportable = false)
);

INSERT INTO omics_clinical.file_kind (code, display_name, is_genomic, exportable, determination_required, audit_reads_required)
VALUES
  ('fastq', 'FASTQ sequencing reads', true, true, true, true),
  ('bam', 'BAM alignment (local scratch only)', true, false, true, true),
  ('h5', 'HDF5 methylation data', true, true, true, true),
  ('qc_json', 'Allow-listed QC JSON', false, true, false, false),
  ('manifest', 'Allow-listed batch manifest', false, true, false, false),
  ('matrix', 'Per-CpG methylation matrix', true, true, true, true)
ON CONFLICT (code) DO UPDATE SET
  display_name = EXCLUDED.display_name,
  is_genomic = EXCLUDED.is_genomic,
  exportable = EXCLUDED.exportable,
  determination_required = EXCLUDED.determination_required,
  audit_reads_required = EXCLUDED.audit_reads_required,
  updated_at_utc = now();

CREATE TABLE IF NOT EXISTS omics_clinical.deidentification_determination (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  study_id integer NOT NULL,
  basis text NOT NULL CHECK (basis IN ('expert_determination', 'safe_harbor')),
  covered_file_kinds text[] NOT NULL
    CHECK (
      cardinality(covered_file_kinds) >= 1
      AND covered_file_kinds <@ ARRAY['fastq', 'h5', 'qc_json', 'manifest', 'matrix']::text[]
      AND NOT ('bam' = ANY(covered_file_kinds))
    ),
  conditions text NOT NULL CHECK (length(btrim(conditions)) BETWEEN 1 AND 1000),
  snp_policy_mode text NOT NULL DEFAULT 'mask'
    CHECK (snp_policy_mode IN ('mask', 'flag', 'refuse_matrix')),
  snp_reference_version varchar(64) NULL,
  determined_at_utc timestamptz NOT NULL,
  review_due_at_utc timestamptz NOT NULL,
  document_sha256 text NOT NULL CHECK (document_sha256 ~ '^[0-9a-f]{64}$'),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'expired', 'revoked')),
  recorded_by_user_id integer NULL,
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  CHECK (review_due_at_utc > determined_at_utc)
);

CREATE INDEX IF NOT EXISTS ix_omics_deid_det_study_status
  ON omics_clinical.deidentification_determination (study_id, status, review_due_at_utc DESC);

-- ---------------------------------------------------------------------------
-- 3. O8 Backing tables: export_batch, intake_batch, append-only gate_record
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.export_batch (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  study_id integer NOT NULL,
  study_code varchar(32) NOT NULL CHECK (study_code ~ '^[A-Z0-9][A-Z0-9_-]{1,31}$'),
  determination_id integer NULL REFERENCES omics_clinical.deidentification_determination (id) ON DELETE RESTRICT,
  file_count integer NOT NULL CHECK (file_count >= 0),
  status text NOT NULL CHECK (status IN ('prepared', 'admitted', 'refused')),
  created_by_user_id integer NULL,
  created_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS omics_clinical.intake_batch (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  study_id integer NOT NULL,
  study_code varchar(32) NOT NULL CHECK (study_code ~ '^[A-Z0-9][A-Z0-9_-]{1,31}$'),
  export_batch_id bigint NULL REFERENCES omics_clinical.export_batch (id) ON DELETE RESTRICT,
  file_count integer NOT NULL CHECK (file_count >= 0),
  status text NOT NULL CHECK (status IN ('admitted', 'refused')),
  reason_code varchar(64) NOT NULL DEFAULT 'ok',
  admitted_by_user_id integer NULL,
  admitted_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS omics_clinical.gate_record (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  batch_kind text NOT NULL CHECK (batch_kind IN ('export', 'intake')),
  batch_id bigint NULL,
  study_id integer NOT NULL,
  study_code varchar(32) NOT NULL CHECK (study_code ~ '^[A-Z0-9][A-Z0-9_-]{1,31}$'),
  determination_id integer NULL REFERENCES omics_clinical.deidentification_determination (id) ON DELETE RESTRICT,
  object_key varchar(128) NULL CHECK (
    object_key IS NULL
    OR object_key ~ '^[A-Z0-9][A-Z0-9_-]{1,31}/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.[a-z0-9][a-z0-9._-]{0,31}$'
  ),
  file_kind varchar(32) NOT NULL,
  plaintext_sha256 text NULL CHECK (plaintext_sha256 IS NULL OR plaintext_sha256 ~ '^[0-9a-f]{64}$'),
  ciphertext_sha256 text NULL CHECK (ciphertext_sha256 IS NULL OR ciphertext_sha256 ~ '^[0-9a-f]{64}$'),
  decision text NOT NULL CHECK (decision IN ('admitted', 'refused')),
  reason_code varchar(64) NOT NULL,
  actor_user_id integer NULL,
  recorded_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_omics_gate_record_object_key
  ON omics_clinical.gate_record (object_key, decision);

CREATE INDEX IF NOT EXISTS ix_omics_gate_record_study
  ON omics_clinical.gate_record (study_id, recorded_at_utc DESC);

COMMENT ON TABLE omics_clinical.gate_record IS
  'Append-only O8 de-identification gate ledger: UUID keys, SHA-256 digests, and decisions only (never original filenames).';

REVOKE ALL ON omics_clinical.gate_record FROM PUBLIC;

CREATE OR REPLACE FUNCTION omics_clinical.fn_gate_record_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  RAISE EXCEPTION 'omics_clinical.gate_record is append-only'
    USING ERRCODE = 'insufficient_privilege';
END;
$$;

DO $register_gate_ledger$
BEGIN
  IF to_regprocedure('portal.sp_ledger_register(text,regclass,text,text,text[])') IS NOT NULL THEN
    DROP TRIGGER IF EXISTS trg_gate_record_guard ON omics_clinical.gate_record;
    DROP TRIGGER IF EXISTS trg_gate_record_no_truncate ON omics_clinical.gate_record;
    PERFORM portal.sp_ledger_register(
      'omics_clinical.gate_record',
      'omics_clinical.gate_record'::regclass,
      'id',
      'GoliathOmics O8 export/intake gate ledger (UUID keys, SHA-256, and closed reason codes only)'
    );
  ELSE
    CREATE OR REPLACE TRIGGER trg_gate_record_guard
      BEFORE UPDATE OR DELETE ON omics_clinical.gate_record
      FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_gate_record_guard();
    CREATE OR REPLACE TRIGGER trg_gate_record_no_truncate
      BEFORE TRUNCATE ON omics_clinical.gate_record
      FOR EACH STATEMENT EXECUTE FUNCTION omics_clinical.fn_gate_record_guard();
  END IF;
END
$register_gate_ledger$;

-- ---------------------------------------------------------------------------
-- 4. O15 Backing tables: cpg_matrix_policy & cpg_matrix_record
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.cpg_matrix_policy (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  study_id integer NOT NULL,
  determination_id integer NULL REFERENCES omics_clinical.deidentification_determination (id) ON DELETE RESTRICT,
  genome_build varchar(32) NOT NULL CHECK (genome_build IN ('GRCh38', 'GRCh37', 'T2T-CHM13')),
  allow_per_cpg_matrix boolean NOT NULL DEFAULT false,
  snp_action varchar(16) NOT NULL DEFAULT 'mask' CHECK (snp_action IN ('mask', 'flag', 'refuse')),
  reference_version varchar(64) NOT NULL CHECK (length(btrim(reference_version)) BETWEEN 1 AND 64),
  policy_version varchar(64) NOT NULL CHECK (length(btrim(policy_version)) BETWEEN 1 AND 64),
  is_active boolean NOT NULL DEFAULT true,
  updated_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_omics_cpg_matrix_policy_study_build
  ON omics_clinical.cpg_matrix_policy (study_id, genome_build)
  WHERE is_active = true;

CREATE TABLE IF NOT EXISTS omics_clinical.cpg_matrix_record (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  study_id integer NOT NULL,
  policy_id integer NOT NULL REFERENCES omics_clinical.cpg_matrix_policy (id) ON DELETE RESTRICT,
  object_key varchar(128) NOT NULL CHECK (
    object_key ~ '^[A-Z0-9][A-Z0-9_-]{1,31}/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.[a-z0-9][a-z0-9._-]{0,31}$'
  ),
  genome_build varchar(32) NOT NULL CHECK (genome_build IN ('GRCh38', 'GRCh37', 'T2T-CHM13')),
  policy_version varchar(64) NOT NULL,
  reference_version varchar(64) NOT NULL,
  snp_action varchar(16) NOT NULL CHECK (snp_action IN ('mask', 'flag', 'refuse')),
  total_cpgs integer NOT NULL CHECK (total_cpgs >= 0),
  snp_overlapping_cpgs integer NOT NULL CHECK (snp_overlapping_cpgs >= 0),
  masked_cpgs integer NOT NULL CHECK (masked_cpgs >= 0),
  flagged_cpgs integer NOT NULL CHECK (flagged_cpgs >= 0),
  matrix_sha256 text NOT NULL CHECK (matrix_sha256 ~ '^[0-9a-f]{64}$'),
  recorded_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_omics_cpg_matrix_record_study
  ON omics_clinical.cpg_matrix_record (study_id, recorded_at_utc DESC);

-- ---------------------------------------------------------------------------
-- 5. O14 Methods: Record, Revoke, ExpireDue, CheckFileKind
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.sp_deid_determination_record(
  p_study_id integer,
  p_basis text,
  p_covered_file_kinds text[],
  p_conditions text,
  p_determined_at_utc timestamptz,
  p_review_due_at_utc timestamptz,
  p_document_sha256 text,
  p_snp_policy_mode text DEFAULT 'mask',
  p_snp_reference_version text DEFAULT NULL,
  p_actor_user_id integer DEFAULT NULL
)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_id integer;
  v_kind text;
  v_exportable boolean;
BEGIN
  IF p_study_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS400', 'study_id_required');
  END IF;
  IF p_basis NOT IN ('expert_determination', 'safe_harbor') THEN
    PERFORM portal.fn_semantic_raise('GS400', 'determination_basis_invalid');
  END IF;
  IF p_covered_file_kinds IS NULL OR cardinality(p_covered_file_kinds) = 0 THEN
    PERFORM portal.fn_semantic_raise('GS400', 'covered_file_kinds_required');
  END IF;
  FOREACH v_kind IN ARRAY p_covered_file_kinds LOOP
    SELECT fk.exportable INTO v_exportable
    FROM omics_clinical.file_kind fk
    WHERE fk.code = v_kind;
    IF NOT FOUND THEN
      PERFORM portal.fn_semantic_raise('GS400', 'file_kind_unknown');
    END IF;
    IF NOT v_exportable THEN
      PERFORM portal.fn_semantic_raise('GS400', 'file_kind_not_exportable');
    END IF;
  END LOOP;
  IF p_document_sha256 IS NULL OR lower(p_document_sha256) !~ '^[0-9a-f]{64}$' THEN
    PERFORM portal.fn_semantic_raise('GS400', 'determination_document_sha256_invalid');
  END IF;
  IF p_determined_at_utc IS NULL OR p_review_due_at_utc IS NULL OR p_review_due_at_utc <= p_determined_at_utc THEN
    PERFORM portal.fn_semantic_raise('GS400', 'determination_validity_window_invalid');
  END IF;

  INSERT INTO omics_clinical.deidentification_determination (
    study_id,
    basis,
    covered_file_kinds,
    conditions,
    snp_policy_mode,
    snp_reference_version,
    determined_at_utc,
    review_due_at_utc,
    document_sha256,
    status,
    recorded_by_user_id
  ) VALUES (
    p_study_id,
    p_basis,
    p_covered_file_kinds,
    p_conditions,
    COALESCE(p_snp_policy_mode, 'mask'),
    NULLIF(btrim(COALESCE(p_snp_reference_version, '')), ''),
    p_determined_at_utc,
    p_review_due_at_utc,
    lower(p_document_sha256),
    CASE WHEN p_review_due_at_utc <= now() THEN 'expired' ELSE 'active' END,
    p_actor_user_id
  )
  RETURNING id INTO v_id;

  RETURN v_id;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_deid_determination_revoke(
  p_determination_id integer
)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_n integer;
BEGIN
  UPDATE omics_clinical.deidentification_determination
  SET status = 'revoked'
  WHERE id = p_determination_id
    AND status <> 'revoked';
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n > 0;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_deid_determination_expire_due()
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_n integer;
BEGIN
  UPDATE omics_clinical.deidentification_determination
  SET status = 'expired'
  WHERE status = 'active'
    AND review_due_at_utc <= now();
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_check_file_kind_export_allowed(
  p_study_id integer,
  p_file_kind text
)
RETURNS jsonb
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_fk record;
  v_det_id integer;
BEGIN
  SELECT fk.* INTO v_fk
  FROM omics_clinical.file_kind fk
  WHERE fk.code = p_file_kind;

  IF NOT FOUND THEN
    RETURN jsonb_build_object(
      'allowed', false,
      'reason_code', 'file_kind_unknown',
      'determination_id', NULL
    );
  END IF;

  IF NOT v_fk.exportable THEN
    RETURN jsonb_build_object(
      'allowed', false,
      'reason_code', 'file_kind_not_exportable',
      'determination_id', NULL
    );
  END IF;

  IF NOT v_fk.determination_required THEN
    RETURN jsonb_build_object(
      'allowed', true,
      'reason_code', 'ok',
      'determination_id', NULL
    );
  END IF;

  SELECT d.id INTO v_det_id
  FROM omics_clinical.deidentification_determination d
  WHERE d.study_id = p_study_id
    AND d.status = 'active'
    AND d.determined_at_utc <= now()
    AND d.review_due_at_utc > now()
    AND p_file_kind = ANY(d.covered_file_kinds)
  ORDER BY d.review_due_at_utc DESC, d.id DESC
  LIMIT 1;

  IF v_det_id IS NULL THEN
    RETURN jsonb_build_object(
      'allowed', false,
      'reason_code', 'determination_missing_or_expired',
      'determination_id', NULL
    );
  END IF;

  RETURN jsonb_build_object(
    'allowed', true,
    'reason_code', 'ok',
    'determination_id', v_det_id
  );
END;
$$;

-- ---------------------------------------------------------------------------
-- 6. O8 IntakeBatch.Admit & GateRecord lookup
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.sp_intake_batch_admit(
  p_study_id integer,
  p_study_code text,
  p_files jsonb,
  p_actor_user_id integer DEFAULT NULL
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_auth jsonb;
  v_batch_id bigint;
  v_file jsonb;
  v_file_count integer := 0;
  v_reason text := 'ok';
  v_obj_key text;
  v_kind text;
  v_sha text;
  v_cipher_sha text;
  v_parse_ok boolean;
  v_kind_check jsonb;
  v_det_id integer := NULL;
  v_key_re constant text := '^[A-Z0-9][A-Z0-9_-]{1,31}/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.[a-z0-9][a-z0-9._-]{0,31}$';
  v_gate_ids bigint[] := ARRAY[]::bigint[];
  v_gid bigint;
BEGIN
  IF p_study_id IS NULL OR p_study_code IS NULL OR p_study_code !~ '^[A-Z0-9][A-Z0-9_-]{1,31}$' THEN
    PERFORM portal.fn_semantic_raise('GS400', 'study_id_and_valid_study_code_required');
  END IF;

  IF p_files IS NULL OR jsonb_typeof(p_files) <> 'array' OR jsonb_array_length(p_files) = 0 THEN
    v_reason := 'batch_empty';
  ELSE
    v_file_count := jsonb_array_length(p_files);
  END IF;

  -- Check active DUA (O12)
  IF v_reason = 'ok' THEN
    v_auth := omics_clinical.fn_study_check_authorization(p_study_id, NULL, NULL);
    IF NOT COALESCE((v_auth->>'authorized')::boolean, false) THEN
      v_reason := COALESCE(v_auth->>'reason_code', 'dua_missing');
    END IF;
  END IF;

  -- Validate every file in the batch (whole-batch admission gate)
  IF v_reason = 'ok' THEN
    FOR v_file IN SELECT value FROM jsonb_array_elements(p_files)
    LOOP
      IF jsonb_typeof(v_file) <> 'object' THEN
        v_reason := 'file_entry_invalid';
        EXIT;
      END IF;

      v_obj_key := COALESCE(v_file->>'object_key', '');
      v_kind := COALESCE(v_file->>'file_kind', '');
      v_sha := lower(COALESCE(v_file->>'plaintext_sha256', ''));
      v_parse_ok := COALESCE((v_file->>'parse_ok')::boolean, false);

      IF NOT v_parse_ok THEN
        v_reason := 'file_unparseable';
        EXIT;
      END IF;

      IF v_obj_key !~ v_key_re OR split_part(v_obj_key, '/', 1) <> p_study_code THEN
        v_reason := 'invalid_uuid_object_key';
        EXIT;
      END IF;

      IF v_sha !~ '^[0-9a-f]{64}$' THEN
        v_reason := 'invalid_sha256';
        EXIT;
      END IF;

      v_kind_check := omics_clinical.fn_check_file_kind_export_allowed(p_study_id, v_kind);
      IF NOT COALESCE((v_kind_check->>'allowed')::boolean, false) THEN
        v_reason := COALESCE(v_kind_check->>'reason_code', 'determination_missing_or_expired');
        EXIT;
      END IF;
      IF v_kind_check->>'determination_id' IS NOT NULL THEN
        v_det_id := (v_kind_check->>'determination_id')::integer;
      END IF;
    END LOOP;
  END IF;

  INSERT INTO omics_clinical.intake_batch (
    study_id, study_code, file_count, status, reason_code, admitted_by_user_id
  ) VALUES (
    p_study_id,
    p_study_code,
    v_file_count,
    CASE WHEN v_reason = 'ok' THEN 'admitted' ELSE 'refused' END,
    v_reason,
    COALESCE(p_actor_user_id, omics_clinical.fn_setting_int('goliath.actor_user_id'))
  )
  RETURNING id INTO v_batch_id;

  IF v_reason = 'ok' THEN
    FOR v_file IN SELECT value FROM jsonb_array_elements(p_files)
    LOOP
      v_obj_key := v_file->>'object_key';
      v_kind := v_file->>'file_kind';
      v_sha := lower(v_file->>'plaintext_sha256');
      v_cipher_sha := NULLIF(lower(COALESCE(v_file->>'ciphertext_sha256', '')), '');
      v_kind_check := omics_clinical.fn_check_file_kind_export_allowed(p_study_id, v_kind);

      INSERT INTO omics_clinical.gate_record (
        batch_kind, batch_id, study_id, study_code, determination_id,
        object_key, file_kind, plaintext_sha256, ciphertext_sha256,
        decision, reason_code, actor_user_id
      ) VALUES (
        'intake',
        v_batch_id,
        p_study_id,
        p_study_code,
        NULLIF(v_kind_check->>'determination_id', '')::integer,
        v_obj_key,
        v_kind,
        v_sha,
        v_cipher_sha,
        'admitted',
        'ok',
        COALESCE(p_actor_user_id, omics_clinical.fn_setting_int('goliath.actor_user_id'))
      )
      RETURNING id INTO v_gid;
      v_gate_ids := array_append(v_gate_ids, v_gid);
    END LOOP;
  ELSE
    -- Record a single batch-level refusal gate record with NO non-UUID key or raw filename.
    INSERT INTO omics_clinical.gate_record (
      batch_kind, batch_id, study_id, study_code, determination_id,
      object_key, file_kind, plaintext_sha256, ciphertext_sha256,
      decision, reason_code, actor_user_id
    ) VALUES (
      'intake',
      v_batch_id,
      p_study_id,
      p_study_code,
      v_det_id,
      NULL,
      CASE WHEN v_kind IN ('fastq', 'bam', 'h5', 'qc_json', 'manifest', 'matrix') THEN v_kind ELSE 'unknown' END,
      NULL,
      NULL,
      'refused',
      v_reason,
      COALESCE(p_actor_user_id, omics_clinical.fn_setting_int('goliath.actor_user_id'))
    )
    RETURNING id INTO v_gid;
    v_gate_ids := array_append(v_gate_ids, v_gid);
  END IF;

  RETURN jsonb_build_object(
    'admitted', v_reason = 'ok',
    'status', CASE WHEN v_reason = 'ok' THEN 'admitted' ELSE 'refused' END,
    'reason_code', v_reason,
    'intake_batch_id', v_batch_id,
    'gate_record_ids', to_jsonb(v_gate_ids)
  );
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_object_has_admitted_gate_record(
  p_object_key text
)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, pg_temp
AS $$
  SELECT EXISTS (
    SELECT 1
    FROM omics_clinical.gate_record g
    WHERE g.object_key = p_object_key
      AND g.decision = 'admitted'
  );
$$;

-- ---------------------------------------------------------------------------
-- 7. O15 CpgMatrixPolicy.Apply
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.sp_cpg_matrix_policy_apply(
  p_study_id integer,
  p_genome_build text,
  p_object_key text,
  p_total_cpgs integer,
  p_snp_overlapping_cpgs integer,
  p_masked_cpgs integer,
  p_flagged_cpgs integer,
  p_matrix_sha256 text
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_pol record;
  v_det_check jsonb;
  v_rec_id bigint;
BEGIN
  SELECT p.* INTO v_pol
  FROM omics_clinical.cpg_matrix_policy p
  WHERE p.study_id = p_study_id
    AND p.genome_build = p_genome_build
    AND p.is_active = true
  LIMIT 1;

  IF NOT FOUND OR NOT v_pol.allow_per_cpg_matrix OR v_pol.snp_action = 'refuse' THEN
    RETURN jsonb_build_object(
      'allowed', false,
      'reason_code', 'per_cpg_matrix_not_allowed_for_study',
      'record_id', NULL
    );
  END IF;

  v_det_check := omics_clinical.fn_check_file_kind_export_allowed(p_study_id, 'matrix');
  IF NOT COALESCE((v_det_check->>'allowed')::boolean, false) THEN
    RETURN jsonb_build_object(
      'allowed', false,
      'reason_code', COALESCE(v_det_check->>'reason_code', 'determination_missing_or_expired'),
      'record_id', NULL
    );
  END IF;

  IF p_matrix_sha256 IS NULL OR lower(p_matrix_sha256) !~ '^[0-9a-f]{64}$' THEN
    PERFORM portal.fn_semantic_raise('GS400', 'invalid_matrix_sha256');
  END IF;

  INSERT INTO omics_clinical.cpg_matrix_record (
    study_id, policy_id, object_key, genome_build,
    policy_version, reference_version, snp_action,
    total_cpgs, snp_overlapping_cpgs, masked_cpgs, flagged_cpgs, matrix_sha256
  ) VALUES (
    p_study_id, v_pol.id, p_object_key, p_genome_build,
    v_pol.policy_version, v_pol.reference_version, v_pol.snp_action,
    p_total_cpgs, p_snp_overlapping_cpgs, p_masked_cpgs, p_flagged_cpgs, lower(p_matrix_sha256)
  )
  RETURNING id INTO v_rec_id;

  RETURN jsonb_build_object(
    'allowed', true,
    'reason_code', 'ok',
    'record_id', v_rec_id,
    'policy_version', v_pol.policy_version,
    'reference_version', v_pol.reference_version,
    'snp_action', v_pol.snp_action
  );
END;
$$;

-- ---------------------------------------------------------------------------
-- 8. Register Meta methods (ImplKind = 'sql')
-- ---------------------------------------------------------------------------
DO $register_o14_o8_o15_methods$
DECLARE
  v_det_cls integer;
  v_int_cls integer;
  v_cpg_cls integer;
BEGIN
  SELECT c."ID" INTO v_det_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/DeidentificationDetermination' LIMIT 1;
  IF v_det_cls IS NOT NULL THEN
    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    VALUES
      (
        v_det_cls, 'Record',
        'Record an Expert Determination or Safe Harbor determination covering exportable file kinds (O14).',
        'sql', 'omics_clinical.sp_deid_determination_record', false
      ),
      (
        v_det_cls, 'Revoke',
        'Revoke an active de-identification determination (O14).',
        'sql', 'omics_clinical.sp_deid_determination_revoke', false
      ),
      (
        v_det_cls, 'ExpireDue',
        'Mark active determinations past review_due_at_utc as expired (O14).',
        'sql', 'omics_clinical.sp_deid_determination_expire_due', false
      ),
      (
        v_det_cls, 'CheckFileKind',
        'Check whether a file kind is in catalog, exportable, and covered by an active determination (O14).',
        'sql', 'omics_clinical.fn_check_file_kind_export_allowed', false
      )
    ON CONFLICT ("ClassID", "Name") DO UPDATE SET
      "Description" = EXCLUDED."Description",
      "ImplKind" = EXCLUDED."ImplKind",
      "ImplRef" = EXCLUDED."ImplRef",
      "IsAbstract" = EXCLUDED."IsAbstract";
  END IF;

  SELECT c."ID" INTO v_int_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/IntakeBatch' LIMIT 1;
  IF v_int_cls IS NOT NULL THEN
    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    VALUES (
      v_int_cls, 'Admit',
      'Admit a de-identified file batch only when DUA (O12), determination (O14), UUID keys, SHA-256, and parsing pass; logs GateRecord (O8).',
      'sql', 'omics_clinical.sp_intake_batch_admit', false
    )
    ON CONFLICT ("ClassID", "Name") DO UPDATE SET
      "Description" = EXCLUDED."Description",
      "ImplKind" = EXCLUDED."ImplKind",
      "ImplRef" = EXCLUDED."ImplRef",
      "IsAbstract" = EXCLUDED."IsAbstract";
  END IF;

  SELECT c."ID" INTO v_cpg_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/CpgMatrixPolicy' LIMIT 1;
  IF v_cpg_cls IS NOT NULL THEN
    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    VALUES (
      v_cpg_cls, 'Apply',
      'Enforce study per-CpG matrix permission and record SNP mask/flag policy version with stored matrix (O15).',
      'sql', 'omics_clinical.sp_cpg_matrix_policy_apply', false
    )
    ON CONFLICT ("ClassID", "Name") DO UPDATE SET
      "Description" = EXCLUDED."Description",
      "ImplKind" = EXCLUDED."ImplKind",
      "ImplRef" = EXCLUDED."ImplRef",
      "IsAbstract" = EXCLUDED."IsAbstract";
  END IF;
END
$register_o14_o8_o15_methods$;
