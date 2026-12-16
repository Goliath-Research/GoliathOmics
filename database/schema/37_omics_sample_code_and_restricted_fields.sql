-- 37_omics_sample_code_and_restricted_fields.sql
--
-- PR-C: Sample opaque identity (`sample_code`), duplicate `sample_name` consolidation,
-- and GoliathApp G1 source encryption for `omics/Sample` restricted fields
-- (`sample_name`, `age`, `height`, `weight`, `extras`).
--
--   * Add server-generated unique non-identifying `portal."Samples"."SampleCode"` and
--     `omics/Sample.sample_code` (Sensitivity = 'none'); backfill existing rows.
--   * Promote `omics/Sample` fields `sample_name`, `age`, `height`, `weight`, `extras`
--     to `Sensitivity = 'restricted'` (GoliathApp G1 AES-256-GCM ciphertext in Meta).
--     Keep clinical attributes `bmi` and `stage` as `Sensitivity = 'sensitive'`.
--   * Consolidate duplicate `sample_name` on `omics/SequencingRun` and
--     `omics/AlignmentResult`: add `sample_code`, mark `sample_name` deprecated
--     (Required = false, never written or returned by semantic list procs), and keep
--     the field/column in place until explicitly dropped via the gated drop script.
--   * Exclude `SampleName`, `Age`, `Height`, `Weight`, `Extras` from future
--     `omics_clinical.record_history` rows.
--   * Install fail-closed `BEFORE INSERT OR UPDATE` trigger
--     `trg_samples_forbid_plaintext_restricted` on `portal."Samples"` refusing any
--     plaintext write to `SampleName`, `Age`, `Height`, `Weight`, or `Extras` while
--     allowing `NULL`ing during migration, and auto-generating/validating `SampleCode`.
--   * Update `sp_meta_mirror_sample`, `fn_run_alignment_context`,
--     `sp_sequencing_run_record`, `sp_alignment_result_record`, `v_sample`,
--     `fn_semantic_sample_list`, `fn_semantic_sample_create`,
--     `fn_semantic_sequencing_run_list`, `fn_semantic_alignment_result_list`, and
--     `portal.sp_list_group_sample_names`.
--
-- Idempotent. Safe to re-run after files 01-36.

SET client_min_messages = warning;

-- ---------------------------------------------------------------------------
-- 1. Server-side opaque sample_code generator & portal."Samples"."SampleCode"
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.fn_generate_sample_code()
RETURNS text
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_catalog, public, pg_temp
AS $$
DECLARE
  v_letters CONSTANT text := 'ABCDEFGHJKLMNPQRSTUVWXYZ';
  v_alnum CONSTANT text := 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
  v_bytes bytea;
  v_code text;
  v_i integer;
  v_attempt integer := 0;
BEGIN
  LOOP
    v_attempt := v_attempt + 1;
    IF v_attempt > 32 THEN
      RAISE EXCEPTION 'failed to generate unique sample_code after 32 attempts'
        USING ERRCODE = 'GS500';
    END IF;

    v_bytes := gen_random_bytes(8);
    -- First 2 chars are letters so the code never looks like a numeric MRN run;
    -- remaining 6 chars are Crockford-like base32.
    v_code := 'SMP-'
      || substr(v_letters, (get_byte(v_bytes, 0) % length(v_letters)) + 1, 1)
      || substr(v_letters, (get_byte(v_bytes, 1) % length(v_letters)) + 1, 1);
    FOR v_i IN 2..7 LOOP
      v_code := v_code || substr(v_alnum, (get_byte(v_bytes, v_i) % length(v_alnum)) + 1, 1);
    END LOOP;

    IF to_regprocedure('omics_clinical.fn_check_identifier_code(text,text,integer)') IS NOT NULL THEN
      CONTINUE WHEN omics_clinical.fn_check_identifier_code(v_code, 'sample_code', NULL) IS NOT NULL;
    END IF;

    EXIT WHEN NOT EXISTS (
      SELECT 1 FROM portal."Samples" s WHERE s."SampleCode" = v_code
    );
  END LOOP;
  RETURN v_code;
END;
$$;

ALTER TABLE portal."Samples"
  ADD COLUMN IF NOT EXISTS "SampleCode" varchar(32) NULL;

UPDATE portal."Samples"
SET "SampleCode" = omics_clinical.fn_generate_sample_code()
WHERE "SampleCode" IS NULL OR btrim("SampleCode") = '';

ALTER TABLE portal."Samples"
  ALTER COLUMN "SampleCode" SET DEFAULT omics_clinical.fn_generate_sample_code();

ALTER TABLE portal."Samples"
  ALTER COLUMN "SampleCode" SET NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS ux_portal_samples_sample_code
  ON portal."Samples" ("SampleCode");

COMMENT ON COLUMN portal."Samples"."SampleCode" IS
  'Server-generated unique non-identifying sample code (O22 compliant) used as Label, join key, and UI/export/worker reference.';
COMMENT ON COLUMN portal."Samples"."SampleName" IS
  'Retired legacy plaintext column for restricted sample_name; writes are refused by trg_samples_forbid_plaintext_restricted. Authoritative ciphertext lives in Meta omics/Sample.sample_name via GoliathApp G1.';
COMMENT ON COLUMN portal."Samples"."Age" IS
  'Retired legacy plaintext column for restricted age; writes are refused by trg_samples_forbid_plaintext_restricted. Authoritative ciphertext lives in Meta omics/Sample.age via GoliathApp G1.';
COMMENT ON COLUMN portal."Samples"."Height" IS
  'Retired legacy plaintext column for restricted height; writes are refused by trg_samples_forbid_plaintext_restricted. Authoritative ciphertext lives in Meta omics/Sample.height via GoliathApp G1.';
COMMENT ON COLUMN portal."Samples"."Weight" IS
  'Retired legacy plaintext column for restricted weight; writes are refused by trg_samples_forbid_plaintext_restricted. Authoritative ciphertext lives in Meta omics/Sample.weight via GoliathApp G1.';
COMMENT ON COLUMN portal."Samples"."Extras" IS
  'Retired legacy plaintext column for restricted extras; writes are refused by trg_samples_forbid_plaintext_restricted. Authoritative ciphertext lives in Meta omics/Sample.extras via GoliathApp G1.';

-- ---------------------------------------------------------------------------
-- 2. Register Meta fields on omics/Sample, omics/SequencingRun, omics/AlignmentResult
--    and set G1 restricted sensitivity + mark duplicate sample_name deprecated
-- ---------------------------------------------------------------------------
DO $register_sample_meta_fields$
DECLARE
  v_sample_cls integer;
  v_run_cls integer;
  v_align_cls integer;
  v_has_sensitivity boolean;
BEGIN
  SELECT c."ID" INTO v_sample_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/Sample' LIMIT 1;
  SELECT c."ID" INTO v_run_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/SequencingRun' LIMIT 1;
  SELECT c."ID" INTO v_align_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/AlignmentResult' LIMIT 1;

  PERFORM set_config('goliath.meta_defer_view_refresh', 'on', true);

  SELECT EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = 'Meta'
      AND table_name = 'Fields'
      AND column_name = 'Sensitivity'
  ) INTO v_has_sensitivity;

  IF v_sample_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_sample_cls, 'sample_code', 'omics/meta/string', 'string', '{"type": ["string", "null"]}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_sample_cls, 'height', 'omics/meta/int_nullable', 'int', '{"type": ["integer", "null"]}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_sample_cls, 'weight', 'omics/meta/int_nullable', 'int', '{"type": ["integer", "null"]}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_sample_cls, 'extras', 'omics/meta/json_nullable', 'object', '{"type": ["object", "null"]}'::jsonb, false
    );

    UPDATE "Meta"."Fields"
    SET "Description" = 'Server-generated unique non-identifying sample code (O22 compliant).'
    WHERE "ClassID" = v_sample_cls AND "Name" = 'sample_code';

    UPDATE "Meta"."Fields"
    SET "Description" = 'Restricted anthropometric quasi-identifier (encrypted via GoliathApp G1).'
    WHERE "ClassID" = v_sample_cls AND "Name" IN ('height', 'weight');

    UPDATE "Meta"."Fields"
    SET "Description" = 'Restricted free-form sample metadata/notes JSON (encrypted via GoliathApp G1).'
    WHERE "ClassID" = v_sample_cls AND "Name" = 'extras';

    IF v_has_sensitivity THEN
      UPDATE "Meta"."Fields"
      SET "Sensitivity" = 'none'
      WHERE "ClassID" = v_sample_cls AND "Name" = 'sample_code' AND "Sensitivity" IS DISTINCT FROM 'none';

      UPDATE "Meta"."Fields"
      SET "Sensitivity" = 'restricted'
      WHERE "ClassID" = v_sample_cls
        AND "Name" IN ('sample_name', 'age', 'height', 'weight', 'extras')
        AND "Sensitivity" IS DISTINCT FROM 'restricted';

      UPDATE "Meta"."Fields"
      SET "Sensitivity" = 'sensitive'
      WHERE "ClassID" = v_sample_cls
        AND "Name" IN ('bmi', 'stage')
        AND "Sensitivity" IS DISTINCT FROM 'sensitive';
    END IF;
  END IF;

  IF v_run_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_run_cls, 'sample_code', 'omics/meta/string', 'string', '{"type": ["string", "null"]}'::jsonb, false
    );
    UPDATE "Meta"."Fields"
    SET "Description" = 'Non-identifying sample code resolved from omics/Sample.sample_code.'
    WHERE "ClassID" = v_run_cls AND "Name" = 'sample_code';

    UPDATE "Meta"."Fields"
    SET "Required" = false,
        "Description" = 'DEPRECATED (PR-C): duplicate of omics/Sample.sample_name; use sample_code and sample_id relation. Do not read or write; remove only via gated drop script.'
    WHERE "ClassID" = v_run_cls AND "Name" = 'sample_name';

    IF v_has_sensitivity THEN
      UPDATE "Meta"."Fields"
      SET "Sensitivity" = 'none'
      WHERE "ClassID" = v_run_cls AND "Name" = 'sample_code' AND "Sensitivity" IS DISTINCT FROM 'none';
      UPDATE "Meta"."Fields"
      SET "Sensitivity" = 'restricted'
      WHERE "ClassID" = v_run_cls AND "Name" = 'sample_name' AND "Sensitivity" IS DISTINCT FROM 'restricted';
    END IF;
  END IF;

  IF v_align_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_align_cls, 'sample_code', 'omics/meta/string', 'string', '{"type": ["string", "null"]}'::jsonb, false
    );
    UPDATE "Meta"."Fields"
    SET "Description" = 'Non-identifying sample code resolved from omics/Sample.sample_code.'
    WHERE "ClassID" = v_align_cls AND "Name" = 'sample_code';

    UPDATE "Meta"."Fields"
    SET "Required" = false,
        "Description" = 'DEPRECATED (PR-C): duplicate of omics/Sample.sample_name; use sample_code and sample_id relation. Do not read or write; remove only via gated drop script.'
    WHERE "ClassID" = v_align_cls AND "Name" = 'sample_name';

    IF v_has_sensitivity THEN
      UPDATE "Meta"."Fields"
      SET "Sensitivity" = 'none'
      WHERE "ClassID" = v_align_cls AND "Name" = 'sample_code' AND "Sensitivity" IS DISTINCT FROM 'none';
      UPDATE "Meta"."Fields"
      SET "Sensitivity" = 'restricted'
      WHERE "ClassID" = v_align_cls AND "Name" = 'sample_name' AND "Sensitivity" IS DISTINCT FROM 'restricted';
    END IF;
  END IF;

  PERFORM set_config('goliath.meta_defer_view_refresh', 'off', true);

  IF to_regprocedure('"Meta".sp_class_refresh_view(integer)') IS NOT NULL THEN
    IF v_sample_cls IS NOT NULL THEN
      PERFORM "Meta".sp_class_refresh_view(v_sample_cls);
    END IF;
    IF v_run_cls IS NOT NULL THEN
      PERFORM "Meta".sp_class_refresh_view(v_run_cls);
    END IF;
    IF v_align_cls IS NOT NULL THEN
      PERFORM "Meta".sp_class_refresh_view(v_align_cls);
    END IF;
  END IF;
END
$register_sample_meta_fields$;

-- ---------------------------------------------------------------------------
-- 3. Exclude Sample restricted columns from future omics_clinical.record_history rows
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.fn_record_history_tier1_columns()
RETURNS TABLE (table_name text, excluded_columns text[])
LANGUAGE sql
IMMUTABLE
SET search_path = pg_catalog, pg_temp
AS $$
  VALUES
    ('portal.Patients'::text, ARRAY['YearBorn', 'ExternalID']::text[]),
    ('portal.Samples'::text, ARRAY['SampleName', 'Age', 'Height', 'Weight', 'Extras']::text[]),
    ('portal.SampleImportRow'::text, ARRAY['RawJson', 'CanonicalJson', 'ErrorsJson', 'ConflictsJson']::text[]),
    ('portal.SampleImportBatch'::text, ARRAY['FileName', 'MappingJson']::text[]);
$$;

-- ---------------------------------------------------------------------------
-- 4. Fail-closed DB trigger refusing plaintext writes to Samples restricted cols
--    and ensuring SampleCode is auto-generated and O22-validated
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.fn_trg_samples_forbid_plaintext_restricted()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = omics_clinical, portal, pg_temp
AS $$
BEGIN
  IF NEW."SampleCode" IS NULL OR btrim(NEW."SampleCode") = '' THEN
    NEW."SampleCode" := omics_clinical.fn_generate_sample_code();
  ELSE
    NEW."SampleCode" := btrim(NEW."SampleCode");
    IF to_regprocedure('omics_clinical.fn_validate_identifier_code(text,text,integer,integer)') IS NOT NULL THEN
      PERFORM omics_clinical.fn_validate_identifier_code(NEW."SampleCode", 'sample_code', NULL, NULL);
    END IF;
  END IF;

  IF TG_OP = 'INSERT' THEN
    IF NEW."SampleName" IS NOT NULL THEN
      RAISE EXCEPTION
        'restricted_plaintext_forbidden: portal."Samples"."SampleName" cannot store plaintext; write encrypted sample_name via GoliathApp G1 Meta path (use SampleCode for non-identifying sample references)'
        USING ERRCODE = 'GS400';
    END IF;
    IF NEW."Age" IS NOT NULL THEN
      RAISE EXCEPTION
        'restricted_plaintext_forbidden: portal."Samples"."Age" cannot store plaintext; write encrypted age via GoliathApp G1 Meta path'
        USING ERRCODE = 'GS400';
    END IF;
    IF NEW."Height" IS NOT NULL THEN
      RAISE EXCEPTION
        'restricted_plaintext_forbidden: portal."Samples"."Height" cannot store plaintext; write encrypted height via GoliathApp G1 Meta path'
        USING ERRCODE = 'GS400';
    END IF;
    IF NEW."Weight" IS NOT NULL THEN
      RAISE EXCEPTION
        'restricted_plaintext_forbidden: portal."Samples"."Weight" cannot store plaintext; write encrypted weight via GoliathApp G1 Meta path'
        USING ERRCODE = 'GS400';
    END IF;
    IF NEW."Extras" IS NOT NULL THEN
      RAISE EXCEPTION
        'restricted_plaintext_forbidden: portal."Samples"."Extras" cannot store plaintext; write encrypted extras via GoliathApp G1 Meta path'
        USING ERRCODE = 'GS400';
    END IF;
  ELSIF TG_OP = 'UPDATE' THEN
    IF NEW."SampleName" IS NOT NULL AND NEW."SampleName" IS DISTINCT FROM OLD."SampleName" THEN
      RAISE EXCEPTION
        'restricted_plaintext_forbidden: portal."Samples"."SampleName" cannot store plaintext; write encrypted sample_name via GoliathApp G1 Meta path (use SampleCode for non-identifying sample references)'
        USING ERRCODE = 'GS400';
    END IF;
    IF NEW."Age" IS NOT NULL AND NEW."Age" IS DISTINCT FROM OLD."Age" THEN
      RAISE EXCEPTION
        'restricted_plaintext_forbidden: portal."Samples"."Age" cannot store plaintext; write encrypted age via GoliathApp G1 Meta path'
        USING ERRCODE = 'GS400';
    END IF;
    IF NEW."Height" IS NOT NULL AND NEW."Height" IS DISTINCT FROM OLD."Height" THEN
      RAISE EXCEPTION
        'restricted_plaintext_forbidden: portal."Samples"."Height" cannot store plaintext; write encrypted height via GoliathApp G1 Meta path'
        USING ERRCODE = 'GS400';
    END IF;
    IF NEW."Weight" IS NOT NULL AND NEW."Weight" IS DISTINCT FROM OLD."Weight" THEN
      RAISE EXCEPTION
        'restricted_plaintext_forbidden: portal."Samples"."Weight" cannot store plaintext; write encrypted weight via GoliathApp G1 Meta path'
        USING ERRCODE = 'GS400';
    END IF;
    IF NEW."Extras" IS NOT NULL AND NEW."Extras" IS DISTINCT FROM OLD."Extras" THEN
      RAISE EXCEPTION
        'restricted_plaintext_forbidden: portal."Samples"."Extras" cannot store plaintext; write encrypted extras via GoliathApp G1 Meta path'
        USING ERRCODE = 'GS400';
    END IF;
  END IF;

  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_samples_forbid_plaintext_restricted ON portal."Samples";
CREATE TRIGGER trg_samples_forbid_plaintext_restricted
  BEFORE INSERT OR UPDATE ON portal."Samples"
  FOR EACH ROW
  EXECUTE FUNCTION omics_clinical.fn_trg_samples_forbid_plaintext_restricted();

-- ---------------------------------------------------------------------------
-- 5. Update sp_meta_mirror_sample: Label = SampleCode, mirror sample_code,
--    and preserve existing $goliath_enc=v1 ciphertext envelopes on restricted fields
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.fn_is_goliath_enc_v1(p_val jsonb)
RETURNS boolean
LANGUAGE sql
IMMUTABLE
SET search_path = pg_catalog, pg_temp
AS $$
  SELECT p_val IS NOT NULL
    AND jsonb_typeof(p_val) = 'object'
    AND COALESCE(p_val ->> '$goliath_enc', '') = 'v1'
    AND COALESCE(p_val ->> 'alg', '') = 'AES-256-GCM'
    AND NULLIF(btrim(COALESCE(p_val ->> 'data_key_id', '')), '') IS NOT NULL;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_meta_mirror_sample(p_sample_id integer)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
AS $$
DECLARE
  v_class_id integer;
  v_row portal."Samples"%ROWTYPE;
  v_existing_data jsonb;
  v_sample_name jsonb := 'null'::jsonb;
  v_age jsonb := 'null'::jsonb;
  v_height jsonb := 'null'::jsonb;
  v_weight jsonb := 'null'::jsonb;
  v_extras jsonb := 'null'::jsonb;
  v_payload jsonb;
  v_obj_id integer;
BEGIN
  v_class_id := omics_clinical.fn_meta_registry_class_id('sample');
  SELECT * INTO v_row FROM portal."Samples" WHERE "ID" = p_sample_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'sample % not found', p_sample_id;
  END IF;

  IF v_row."MetaObjectID" IS NOT NULL THEN
    SELECT v."Data" INTO v_existing_data
    FROM "Meta"."ObjValues" v
    WHERE v."ObjID" = v_row."MetaObjectID"
      AND v."ClassID" = v_class_id;

    IF v_existing_data IS NOT NULL THEN
      IF omics_clinical.fn_is_goliath_enc_v1(v_existing_data -> 'sample_name') THEN
        v_sample_name := v_existing_data -> 'sample_name';
      END IF;
      IF omics_clinical.fn_is_goliath_enc_v1(v_existing_data -> 'age') THEN
        v_age := v_existing_data -> 'age';
      END IF;
      IF omics_clinical.fn_is_goliath_enc_v1(v_existing_data -> 'height') THEN
        v_height := v_existing_data -> 'height';
      END IF;
      IF omics_clinical.fn_is_goliath_enc_v1(v_existing_data -> 'weight') THEN
        v_weight := v_existing_data -> 'weight';
      END IF;
      IF omics_clinical.fn_is_goliath_enc_v1(v_existing_data -> 'extras') THEN
        v_extras := v_existing_data -> 'extras';
      END IF;
    END IF;
  END IF;

  v_payload := jsonb_build_object(
    'Label', v_row."SampleCode",
    'legacy_sample_id', v_row."ID",
    'patient_id', v_row."PatientID",
    'customer_id', v_row."CustomerID",
    'disease_id', v_row."DiseaseID",
    'sample_code', v_row."SampleCode",
    'sample_name', v_sample_name,
    'age', v_age,
    'height', v_height,
    'weight', v_weight,
    'extras', v_extras,
    'bmi', v_row."BMI",
    'stage', v_row."Stage"
  );

  IF v_row."MetaObjectID" IS NULL THEN
    v_obj_id := "Meta".sp_obj_insert(v_class_id, v_payload);
    UPDATE portal."Samples" SET "MetaObjectID" = v_obj_id WHERE "ID" = p_sample_id;
  ELSE
    PERFORM "Meta".sp_obj_update(v_row."MetaObjectID", v_payload);
    v_obj_id := v_row."MetaObjectID";
  END IF;
  RETURN v_obj_id;
END;
$$;

-- ---------------------------------------------------------------------------
-- 6. Consolidate duplicate sample_name on SequencingRun & AlignmentResult:
--    resolve by SampleCode first, derive Label from accession/sample_code,
--    write sample_code + sample_id, stop writing deprecated sample_name
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.fn_run_alignment_context(
  p_workflow_instance_id bigint,
  p_sample_name text
)
RETURNS TABLE (sample_id integer, study_id bigint, scope_id integer)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, portal, cfg, omics_clinical, pg_temp
AS $$
  WITH by_code AS (
    SELECT s."ID" AS id
    FROM portal."Samples" s
    WHERE s."SampleCode" = p_sample_name
    LIMIT 1
  ), by_legacy_name AS (
    SELECT CASE WHEN count(*) = 1 THEN min(s."ID") END AS id
    FROM portal."Samples" s
    WHERE s."SampleName" = p_sample_name
  ), smp AS (
    SELECT COALESCE((SELECT id FROM by_code), (SELECT id FROM by_legacy_name)) AS id
  ), sty AS (
    SELECT CASE WHEN count(DISTINCT sil.study_row_id) = 1 THEN min(sil.study_row_id) END AS id
    FROM cfg.study_instance_link sil WHERE sil.workflow_instance_id = p_workflow_instance_id
  )
  SELECT
    smp.id,
    sty.id,
    COALESCE(
      (SELECT l.scope_id FROM omics_clinical.study_meta_link l WHERE l.study_row_id = sty.id),
      (SELECT sm."ScopeID" FROM portal."Samples" s
         JOIN portal."ScopedMetaObjects" sm ON sm."ObjID" = s."MetaObjectID"
        WHERE s."ID" = smp.id)
    )
  FROM smp, sty;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_sequencing_run_record(p_node_execution_id bigint)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, portal, omics_clinical, pg_temp
AS $$
DECLARE
  v_src record;
  v_ctx record;
  v_sample text;
  v_sample_code text;
  v_files text[];
  v_accession text;
  v_doc jsonb;
BEGIN
  SELECT * INTO v_src FROM omics_clinical.fn_run_alignment_source(p_node_execution_id, 'omics/SequencingRun');
  IF NOT FOUND THEN
    RAISE EXCEPTION 'node execution % is not a succeeded sequencing-run ingest', p_node_execution_id;
  END IF;
  v_sample := NULLIF(btrim(COALESCE(
    v_src.output_json->>'sampleCode',
    v_src.input_json->>'sampleCode',
    v_src.output_json->>'sampleId',
    v_src.input_json->>'sampleId',
    ''
  )), '');
  IF v_sample IS NULL THEN
    RAISE EXCEPTION 'node execution % has no sampleId', p_node_execution_id;
  END IF;
  SELECT array_agg(f ORDER BY ord) INTO v_files
  FROM jsonb_array_elements_text(
    CASE WHEN jsonb_typeof(v_src.output_json->'fastqFiles') = 'array' THEN v_src.output_json->'fastqFiles' ELSE '[]'::jsonb END
  ) WITH ORDINALITY AS t(f, ord);
  SELECT * INTO v_ctx FROM omics_clinical.fn_run_alignment_context(v_src.workflow_instance_id, v_sample);

  IF v_ctx.sample_id IS NOT NULL THEN
    SELECT s."SampleCode" INTO v_sample_code FROM portal."Samples" s WHERE s."ID" = v_ctx.sample_id;
  ELSIF to_regprocedure('omics_clinical.fn_check_identifier_code(text,text,integer)') IS NOT NULL
        AND omics_clinical.fn_check_identifier_code(v_sample, 'sample_code', NULL) IS NULL THEN
    v_sample_code := v_sample;
  ELSE
    v_sample_code := NULL;
  END IF;

  v_accession := omics_clinical.fn_fastq_run_accession(v_files);
  v_doc := jsonb_strip_nulls(jsonb_build_object(
    'Label', COALESCE(v_accession, v_sample_code, 'RUN-' || v_src.workflow_instance_id::text)
             || ' (run ' || v_src.workflow_instance_id || ', step ' || v_src.node_execution_id || ')',
    'source_node_execution_id', v_src.node_execution_id,
    'workflow_instance_id', v_src.workflow_instance_id,
    'sample_code', v_sample_code,
    'sample_id', v_ctx.sample_id,
    'study_id', v_ctx.study_id,
    'run_accession', v_accession,
    'fastq_files', to_jsonb(v_files),
    'fastq_count', COALESCE(cardinality(v_files), 0),
    'ingested_at_utc', omics_clinical.fn_utc_iso(v_src.ended_at_utc)
  ));
  RETURN omics_clinical.sp_run_alignment_upsert(v_src.node_execution_id, 'omics/SequencingRun', v_doc, v_ctx.scope_id);
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_alignment_result_record(p_node_execution_id bigint)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, portal, omics_clinical, pg_temp
AS $$
DECLARE
  v_src record;
  v_ctx record;
  v_sample text;
  v_sample_code text;
  v_run_ne bigint;
  v_bam text;
  v_doc jsonb;
BEGIN
  SELECT * INTO v_src FROM omics_clinical.fn_run_alignment_source(p_node_execution_id, 'omics/AlignmentResult');
  IF NOT FOUND THEN
    RAISE EXCEPTION 'node execution % is not a succeeded alignment step', p_node_execution_id;
  END IF;
  v_sample := NULLIF(btrim(COALESCE(
    v_src.output_json->>'sampleCode',
    v_src.input_json->>'sampleCode',
    v_src.output_json->>'sampleId',
    v_src.input_json->>'sampleId',
    ''
  )), '');
  IF v_sample IS NULL THEN
    RAISE EXCEPTION 'node execution % has no sampleId', p_node_execution_id;
  END IF;

  SELECT ne.id INTO v_run_ne
  FROM wf.node_execution ne
  JOIN wf.workflow_node wn ON wn.id = ne.workflow_node_id
  JOIN wf.workflow_action wa ON wa.id = wn.workflow_action_id
  JOIN omics_clinical.wf_meta_object_source s ON s.action_name = wa.action_name AND s.class_name = 'omics/SequencingRun'
  WHERE ne.workflow_instance_id = v_src.workflow_instance_id
    AND ne.status = 'SUCCEEDED'
    AND COALESCE(
      ne.output_json->>'sampleCode',
      ne.input_json->>'sampleCode',
      ne.output_json->>'sampleId',
      ne.input_json->>'sampleId'
    ) = v_sample
    AND (v_src.started_at_utc IS NULL OR ne.ended_at_utc IS NULL OR ne.ended_at_utc <= v_src.started_at_utc)
  ORDER BY ne.ended_at_utc DESC NULLS LAST, ne.id DESC
  LIMIT 1;
  IF v_run_ne IS NOT NULL THEN
    PERFORM omics_clinical.sp_sequencing_run_record(v_run_ne);
  END IF;

  SELECT * INTO v_ctx FROM omics_clinical.fn_run_alignment_context(v_src.workflow_instance_id, v_sample);
  IF v_ctx.sample_id IS NOT NULL THEN
    SELECT s."SampleCode" INTO v_sample_code FROM portal."Samples" s WHERE s."ID" = v_ctx.sample_id;
  ELSIF to_regprocedure('omics_clinical.fn_check_identifier_code(text,text,integer)') IS NOT NULL
        AND omics_clinical.fn_check_identifier_code(v_sample, 'sample_code', NULL) IS NULL THEN
    v_sample_code := v_sample;
  ELSE
    v_sample_code := NULL;
  END IF;

  v_bam := NULLIF(COALESCE(v_src.output_json->>'bamPath', v_src.output_json->'domainSample'->>'bamPath'), '');

  v_doc := jsonb_strip_nulls(jsonb_build_object(
    'Label', COALESCE(v_sample_code, 'RUN-' || v_src.workflow_instance_id::text)
             || ' ' || replace(v_src.action_name, 'sample.', '')
             || COALESCE(' ' || NULLIF(v_src.input_json->'resolvedConfig'->>'engine', ''), '')
             || ' (run ' || v_src.workflow_instance_id || ', step ' || v_src.node_execution_id || ')',
    'source_node_execution_id', v_src.node_execution_id,
    'workflow_instance_id', v_src.workflow_instance_id,
    'sample_code', v_sample_code,
    'sample_id', v_ctx.sample_id,
    'study_id', v_ctx.study_id,
    'sequencing_run_id', v_run_ne,
    'aligner_action', v_src.action_name,
    'align_engine', NULLIF(v_src.input_json->'resolvedConfig'->>'engine', ''),
    'bam_path', v_bam,
    'output_dir', NULLIF(COALESCE(v_src.output_json->'domainSample'->>'sampleDir', v_src.input_json->>'sampleDir'), ''),
    'qc_metrics_path', NULLIF(v_src.output_json->>'qcMetricsTar', ''),
    'completed_at_utc', omics_clinical.fn_utc_iso(v_src.ended_at_utc)
  ));
  RETURN omics_clinical.sp_run_alignment_upsert(v_src.node_execution_id, 'omics/AlignmentResult', v_doc, v_ctx.scope_id);
END;
$$;

-- ---------------------------------------------------------------------------
-- 7. Masked views & semantic read/write functions for Sample, SequencingRun, AlignmentResult
-- ---------------------------------------------------------------------------
-- Keep exact 8-column signature of omics_clinical.v_sample so re-applying
-- 08_omics_semantic_mvp.sql never fails with "cannot drop columns from view".
CREATE OR REPLACE VIEW omics_clinical.v_sample AS
SELECT
  s."ID" AS sample_id,
  s."PatientID" AS patient_id,
  s."CustomerID" AS customer_id,
  s."DiseaseID" AS disease_id,
  NULL::text AS sample_name,
  NULL::numeric AS age,
  s."BMI" AS bmi,
  s."Stage"::text AS stage
FROM portal."Samples" s;

DROP FUNCTION IF EXISTS omics_clinical.fn_semantic_sample_list(integer, jsonb, integer);

CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_sample_list(
  p_user_id integer,
  p_params jsonb,
  p_limit integer
)
RETURNS TABLE (
  sample_id integer,
  patient_id integer,
  customer_id integer,
  disease_id integer,
  sample_name text,
  age double precision,
  bmi double precision,
  stage text,
  meta_object_id integer,
  sample_code text
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
AS $$
DECLARE
  v_patient_id integer;
  v_customer_id integer;
  v_disease_id integer;
  v_group_id integer;
  v_sample_code text;
  v_lim integer;
BEGIN
  IF p_user_id IS NULL THEN
    RETURN;
  END IF;
  v_patient_id := NULLIF(p_params->>'patient_id', '')::integer;
  v_customer_id := NULLIF(p_params->>'customer_id', '')::integer;
  v_disease_id := NULLIF(p_params->>'disease_id', '')::integer;
  v_group_id := NULLIF(p_params->>'group_id', '')::integer;
  v_sample_code := NULLIF(btrim(COALESCE(p_params->>'sample_code', '')), '');
  v_lim := GREATEST(0, COALESCE(p_limit, 500));

  RETURN QUERY
  SELECT
    r.sample_id,
    r.patient_id,
    r.customer_id,
    r.disease_id,
    r.sample_name,
    r.age,
    r.bmi,
    r.stage,
    r.meta_object_id,
    r.sample_code
  FROM (
    SELECT
      s."ID" AS sample_id,
      s."PatientID" AS patient_id,
      s."CustomerID" AS customer_id,
      s."DiseaseID" AS disease_id,
      NULL::text AS sample_name,
      NULL::double precision AS age,
      s."BMI"::double precision AS bmi,
      s."Stage"::text AS stage,
      s."MetaObjectID" AS meta_object_id,
      s."SampleCode"::text AS sample_code
    FROM portal."Samples" s
  ) r
  WHERE (r.customer_id IS NULL OR omics_clinical.fn_user_can_access_customer(p_user_id, r.customer_id))
    AND (v_patient_id IS NULL OR r.patient_id = v_patient_id)
    AND (v_customer_id IS NULL OR r.customer_id = v_customer_id)
    AND (v_disease_id IS NULL OR r.disease_id = v_disease_id)
    AND (v_sample_code IS NULL OR r.sample_code = v_sample_code)
    AND (
      v_group_id IS NULL
      OR EXISTS (
        SELECT 1
        FROM portal."GroupSamples" gs
        WHERE gs."GroupID" = v_group_id
          AND gs."SampleID" = r.sample_id
      )
    )
  ORDER BY r.sample_id
  LIMIT v_lim;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_sample_create(
  p_user_id integer,
  p_payload jsonb
)
RETURNS portal.omics_sample_row
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_customer_id integer;
  v_patient_id integer;
  v_sample_code text;
  v_id integer;
  v_row portal.omics_sample_row;
BEGIN
  IF p_user_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS401', 'user required');
  END IF;

  -- Fail closed: restricted sample fields must be written via GoliathApp G1 Meta path.
  IF (p_payload ? 'sample_name')
     AND jsonb_typeof(p_payload -> 'sample_name') <> 'null'
     AND NULLIF(btrim(p_payload ->> 'sample_name'), '') IS NOT NULL THEN
    PERFORM portal.fn_semantic_raise(
      'GS400',
      'restricted_field_requires_g1_encryption: sample_name cannot be written through SQL semantic create; use GoliathApp G1 encrypted Meta path (or sample_code for non-identifying sample references)'
    );
  END IF;
  IF (p_payload ? 'age') AND jsonb_typeof(p_payload -> 'age') <> 'null'
     AND NULLIF(btrim(p_payload ->> 'age'), '') IS NOT NULL THEN
    PERFORM portal.fn_semantic_raise(
      'GS400',
      'restricted_field_requires_g1_encryption: age cannot be written through SQL semantic create; use GoliathApp G1 encrypted Meta path'
    );
  END IF;
  IF (p_payload ? 'height') AND jsonb_typeof(p_payload -> 'height') <> 'null'
     AND NULLIF(btrim(p_payload ->> 'height'), '') IS NOT NULL THEN
    PERFORM portal.fn_semantic_raise(
      'GS400',
      'restricted_field_requires_g1_encryption: height cannot be written through SQL semantic create; use GoliathApp G1 encrypted Meta path'
    );
  END IF;
  IF (p_payload ? 'weight') AND jsonb_typeof(p_payload -> 'weight') <> 'null'
     AND NULLIF(btrim(p_payload ->> 'weight'), '') IS NOT NULL THEN
    PERFORM portal.fn_semantic_raise(
      'GS400',
      'restricted_field_requires_g1_encryption: weight cannot be written through SQL semantic create; use GoliathApp G1 encrypted Meta path'
    );
  END IF;
  IF (p_payload ? 'extras') AND jsonb_typeof(p_payload -> 'extras') <> 'null' THEN
    PERFORM portal.fn_semantic_raise(
      'GS400',
      'restricted_field_requires_g1_encryption: extras cannot be written through SQL semantic create; use GoliathApp G1 encrypted Meta path'
    );
  END IF;

  v_customer_id := NULLIF(p_payload->>'customer_id', '')::integer;
  IF v_customer_id IS NOT NULL
    AND NOT omics_clinical.fn_user_can_access_customer(p_user_id, v_customer_id) THEN
    PERFORM portal.fn_semantic_raise('GS403', 'customer scope denied');
  END IF;
  v_patient_id := NULLIF(p_payload->>'patient_id', '')::integer;
  IF v_patient_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS400', 'patient_id required');
  END IF;

  v_sample_code := NULLIF(btrim(COALESCE(p_payload->>'sample_code', '')), '');
  IF v_sample_code IS NULL THEN
    v_sample_code := omics_clinical.fn_generate_sample_code();
  END IF;

  INSERT INTO portal."Samples" (
    "PatientID", "CustomerID", "DiseaseID", "SampleCode", "SampleName", "Age", "BMI", "Stage"
  )
  VALUES (
    v_patient_id,
    v_customer_id,
    NULLIF(p_payload->>'disease_id', '')::integer,
    v_sample_code,
    NULL,
    NULL,
    NULLIF(p_payload->>'bmi', '')::double precision,
    NULLIF(p_payload->>'stage', '')
  )
  RETURNING "ID" INTO v_id;

  IF omics_clinical.fn_meta_dual_write_enabled('sample') THEN
    PERFORM omics_clinical.sp_meta_mirror_sample(v_id);
  END IF;

  SELECT
    s."ID",
    s."PatientID",
    s."CustomerID",
    s."DiseaseID",
    NULL::text,
    NULL::double precision,
    s."BMI"::double precision,
    s."Stage"::text,
    s."MetaObjectID",
    s."SampleCode"::text
  INTO v_row
  FROM portal."Samples" s
  WHERE s."ID" = v_id;
  RETURN v_row;
END;
$$;

DROP FUNCTION IF EXISTS omics_clinical.fn_semantic_sequencing_run_list(integer, jsonb, integer);

CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_sequencing_run_list(
  p_user_id integer,
  p_params jsonb,
  p_limit integer
)
RETURNS TABLE (
  sequencing_run_id integer,
  source_node_execution_id integer,
  workflow_instance_id integer,
  sample_name text,
  sample_id integer,
  study_id integer,
  lab_batch_id integer,
  run_accession text,
  fastq_count integer,
  ingested_at_utc text,
  sample_code text
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
AS $$
DECLARE
  v_study_id integer;
  v_sample_id integer;
  v_lab_batch_id integer;
  v_lim integer;
BEGIN
  IF p_user_id IS NULL THEN
    RETURN;
  END IF;
  v_study_id := NULLIF(btrim(COALESCE(p_params->>'study_id', '')), '')::integer;
  v_sample_id := NULLIF(btrim(COALESCE(p_params->>'sample_id', '')), '')::integer;
  v_lab_batch_id := NULLIF(btrim(COALESCE(p_params->>'lab_batch_id', '')), '')::integer;
  v_lim := GREATEST(0, COALESCE(p_limit, 500));

  IF to_regclass('"Meta"."VOmicsSequencingRun"') IS NULL THEN
    RETURN;
  END IF;

  RETURN QUERY
  SELECT
    r.sequencing_run_id,
    r.source_node_execution_id,
    r.workflow_instance_id,
    r.sample_name,
    r.sample_id,
    r.study_id,
    r.lab_batch_id,
    r.run_accession,
    r.fastq_count,
    r.ingested_at_utc,
    r.sample_code
  FROM (
    SELECT
      v."ID"::integer AS sequencing_run_id,
      NULLIF(btrim(COALESCE(v.source_node_execution_id::text, '')), '')::integer AS source_node_execution_id,
      NULLIF(btrim(COALESCE(v.workflow_instance_id::text, '')), '')::integer AS workflow_instance_id,
      NULL::text AS sample_name,
      omics_clinical.fn_resolve_sample_meta_id(
        NULLIF(btrim(COALESCE(v.sample_id::text, '')), '')::integer
      ) AS sample_id,
      omics_clinical.fn_resolve_study_meta_id(
        NULLIF(btrim(COALESCE(v.study_id::text, '')), '')::bigint
      ) AS study_id,
      omics_clinical.fn_resolve_lab_batch_meta_id(
        NULLIF(btrim(COALESCE(v.lab_batch_id::text, '')), '')::integer
      ) AS lab_batch_id,
      v.run_accession::text AS run_accession,
      NULLIF(btrim(COALESCE(v.fastq_count::text, '')), '')::integer AS fastq_count,
      v.ingested_at_utc::text AS ingested_at_utc,
      COALESCE(
        NULLIF(btrim(COALESCE(v.sample_code::text, '')), ''),
        (SELECT s."SampleCode"::text FROM portal."Samples" s
         WHERE s."ID" = NULLIF(btrim(COALESCE(v.sample_id::text, '')), '')::integer)
      ) AS sample_code
    FROM "Meta"."VOmicsSequencingRun" v
  ) r
  WHERE (v_study_id IS NULL OR r.study_id = v_study_id)
    AND (v_sample_id IS NULL OR r.sample_id = v_sample_id)
    AND (v_lab_batch_id IS NULL OR r.lab_batch_id = v_lab_batch_id)
  ORDER BY r.sequencing_run_id
  LIMIT v_lim;
END;
$$;

DROP FUNCTION IF EXISTS omics_clinical.fn_semantic_alignment_result_list(integer, jsonb, integer);

CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_alignment_result_list(
  p_user_id integer,
  p_params jsonb,
  p_limit integer
)
RETURNS TABLE (
  alignment_result_id integer,
  source_node_execution_id integer,
  workflow_instance_id integer,
  sample_name text,
  sample_id integer,
  study_id integer,
  sequencing_run_id integer,
  aligner_action text,
  align_engine text,
  bam_path text,
  output_dir text,
  qc_metrics_path text,
  completed_at_utc text,
  sample_code text
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
AS $$
DECLARE
  v_study_id integer;
  v_sample_id integer;
  v_run_id integer;
  v_engine text;
  v_lim integer;
BEGIN
  IF p_user_id IS NULL THEN
    RETURN;
  END IF;
  v_study_id := NULLIF(btrim(COALESCE(p_params->>'study_id', '')), '')::integer;
  v_sample_id := NULLIF(btrim(COALESCE(p_params->>'sample_id', '')), '')::integer;
  v_run_id := NULLIF(btrim(COALESCE(p_params->>'sequencing_run_id', '')), '')::integer;
  v_engine := NULLIF(btrim(COALESCE(p_params->>'align_engine', '')), '');
  v_lim := GREATEST(0, COALESCE(p_limit, 500));

  IF to_regclass('"Meta"."VOmicsAlignmentResult"') IS NULL THEN
    RETURN;
  END IF;

  RETURN QUERY
  SELECT
    r.alignment_result_id,
    r.source_node_execution_id,
    r.workflow_instance_id,
    r.sample_name,
    r.sample_id,
    r.study_id,
    r.sequencing_run_id,
    r.aligner_action,
    r.align_engine,
    r.bam_path,
    r.output_dir,
    r.qc_metrics_path,
    r.completed_at_utc,
    r.sample_code
  FROM (
    SELECT
      v."ID"::integer AS alignment_result_id,
      NULLIF(btrim(COALESCE(v.source_node_execution_id::text, '')), '')::integer AS source_node_execution_id,
      NULLIF(btrim(COALESCE(v.workflow_instance_id::text, '')), '')::integer AS workflow_instance_id,
      NULL::text AS sample_name,
      omics_clinical.fn_resolve_sample_meta_id(
        NULLIF(btrim(COALESCE(v.sample_id::text, '')), '')::integer
      ) AS sample_id,
      omics_clinical.fn_resolve_study_meta_id(
        NULLIF(btrim(COALESCE(v.study_id::text, '')), '')::bigint
      ) AS study_id,
      omics_clinical.fn_resolve_sequencing_run_meta_id(
        NULLIF(btrim(COALESCE(v.sequencing_run_id::text, '')), '')::bigint
      ) AS sequencing_run_id,
      v.aligner_action::text AS aligner_action,
      v.align_engine::text AS align_engine,
      v.bam_path::text AS bam_path,
      v.output_dir::text AS output_dir,
      v.qc_metrics_path::text AS qc_metrics_path,
      v.completed_at_utc::text AS completed_at_utc,
      COALESCE(
        NULLIF(btrim(COALESCE(v.sample_code::text, '')), ''),
        (SELECT s."SampleCode"::text FROM portal."Samples" s
         WHERE s."ID" = NULLIF(btrim(COALESCE(v.sample_id::text, '')), '')::integer)
      ) AS sample_code
    FROM "Meta"."VOmicsAlignmentResult" v
  ) r
  WHERE (v_study_id IS NULL OR r.study_id = v_study_id)
    AND (v_sample_id IS NULL OR r.sample_id = v_sample_id)
    AND (v_run_id IS NULL OR r.sequencing_run_id = v_run_id)
    AND (v_engine IS NULL OR r.align_engine = v_engine)
  ORDER BY r.alignment_result_id
  LIMIT v_lim;
END;
$$;

-- Return non-identifying SampleCode instead of raw sample labels in group sample list API.
CREATE OR REPLACE FUNCTION portal.sp_list_group_sample_names(
  p_group_id integer
)
RETURNS TABLE(
  portal_sample_id integer, lab_sample_id integer, processing_sample_key text
)
LANGUAGE sql STABLE AS $$
  SELECT
    s."ID"  AS portal_sample_id,
    ls."ID" AS lab_sample_id,
    s."SampleCode"::text AS processing_sample_key
  FROM portal."Samples" s
  JOIN portal."GroupSamples" gs ON gs."SampleID" = s."ID"
  LEFT JOIN portal."LabSamples" ls ON ls."SampleID" = s."ID"
  WHERE gs."GroupID" = p_group_id
  ORDER BY s."ID", ls."ID";
$$;

REVOKE ALL ON FUNCTION omics_clinical.fn_generate_sample_code() FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_sample_list(integer, jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_sample_create(integer, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_sequencing_run_list(integer, jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_alignment_result_list(integer, jsonb, integer) FROM PUBLIC;
DO $grant_sample_procs$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'goliath_portal') THEN
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_sample_list(integer, jsonb, integer) TO goliath_portal;
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_sample_create(integer, jsonb) TO goliath_portal;
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_sequencing_run_list(integer, jsonb, integer) TO goliath_portal;
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_alignment_result_list(integer, jsonb, integer) TO goliath_portal;
  END IF;
END
$grant_sample_procs$;
