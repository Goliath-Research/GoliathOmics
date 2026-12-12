-- 26_omics_results_intake.sql
--
-- HIPAA Phase C: O7 — Results-tier Safe Harbor constraints and intake validator.
--
-- Implements:
--   * Extends portal."DiseaseFieldContract" with SafeHarborCategory (enum) and RequiredByStudy (bool).
--   * Registers Meta classes omics/ClinicalFieldContract and omics/ResultsIntake (methods Validate, WriteBatch).
--   * Adds Safe Harbor schema constraints on clinical results tables (year-only, age 0-90 where 90 = 90+,
--     closed enums, bounded numeric ranges, no free-text clinical columns).
--   * Creates append-only read-only gate ledger omics_clinical.results_intake_ledger (counts and closed
--     reason codes ONLY — never raw values) and registers it with GoliathApp H1 when present.
--   * Enforces whole-batch refusal on any Safe Harbor violation (full date, age > 90, sub-state location,
--     name/PHI-like value, uncontracted or not_allowed field, missing required_by_study field).
--
-- All timestamps are UTC timestamptz (*_at_utc). Idempotent: safe to re-run after files 01-25.

SET client_min_messages = warning;

CREATE SCHEMA IF NOT EXISTS omics_clinical;

-- ---------------------------------------------------------------------------
-- 1. Extend portal."DiseaseFieldContract" with SafeHarborCategory & RequiredByStudy
-- ---------------------------------------------------------------------------
ALTER TABLE portal."DiseaseFieldContract"
  ADD COLUMN IF NOT EXISTS "SafeHarborCategory" varchar(32) NOT NULL DEFAULT 'not_allowed';

ALTER TABLE portal."DiseaseFieldContract"
  ADD COLUMN IF NOT EXISTS "RequiredByStudy" boolean NOT NULL DEFAULT false;

DO $contract_constraints$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'ck_disease_field_contract_safe_harbor_category'
  ) THEN
    ALTER TABLE portal."DiseaseFieldContract"
      ADD CONSTRAINT ck_disease_field_contract_safe_harbor_category
      CHECK ("SafeHarborCategory" IN (
        'year_only',
        'age_capped_90',
        'state_or_coarser',
        'categorical',
        'numeric_measure',
        'not_allowed'
      ));
  END IF;
END
$contract_constraints$;

-- ---------------------------------------------------------------------------
-- 2. Safe Harbor schema constraints on clinical results tables
-- ---------------------------------------------------------------------------
DO $results_table_constraints$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_samples_age_safe_harbor') THEN
    ALTER TABLE portal."Samples"
      ADD CONSTRAINT ck_samples_age_safe_harbor
      CHECK ("Age" IS NULL OR ("Age" >= 0 AND "Age" <= 90));
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_samples_bmi_range') THEN
    ALTER TABLE portal."Samples"
      ADD CONSTRAINT ck_samples_bmi_range
      CHECK ("BMI" IS NULL OR ("BMI" > 0 AND "BMI" < 150));
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_samples_height_range') THEN
    ALTER TABLE portal."Samples"
      ADD CONSTRAINT ck_samples_height_range
      CHECK ("Height" IS NULL OR ("Height" > 0 AND "Height" <= 300));
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_samples_weight_range') THEN
    ALTER TABLE portal."Samples"
      ADD CONSTRAINT ck_samples_weight_range
      CHECK ("Weight" IS NULL OR ("Weight" > 0 AND "Weight" <= 500));
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_patients_year_born_range') THEN
    ALTER TABLE portal."Patients"
      ADD CONSTRAINT ck_patients_year_born_range
      CHECK ("YearBorn" IS NULL OR ("YearBorn" BETWEEN 1900 AND 2100));
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_patients_sex_enum') THEN
    ALTER TABLE portal."Patients"
      ADD CONSTRAINT ck_patients_sex_enum
      CHECK ("Sex" IS NULL OR "Sex" IN ('M', 'F', 'O', 'U'));
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_prostate_psa_range') THEN
    ALTER TABLE portal."SamplesProstateCancer"
      ADD CONSTRAINT ck_prostate_psa_range
      CHECK ("PSA" IS NULL OR ("PSA" >= 0 AND "PSA" <= 100000));
  END IF;
END
$results_table_constraints$;

-- ---------------------------------------------------------------------------
-- 3. Meta classes: omics/ClinicalFieldContract & omics/ResultsIntake
-- ---------------------------------------------------------------------------
DO $register_o7_classes$
DECLARE
  v_parent_entity integer;
  v_contract_cls integer;
  v_intake_cls integer;
BEGIN
  PERFORM set_config('goliath.meta_defer_view_refresh', 'on', true);
  SELECT c."ID" INTO v_parent_entity FROM "Meta"."Classes" c WHERE c."Name" = 'platform/Entity' LIMIT 1;

  IF v_parent_entity IS NOT NULL THEN
    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/ClinicalFieldContract', v_parent_entity, 'OmicsClinicalFieldContract'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ClinicalFieldContract');

    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/ResultsIntake', v_parent_entity, 'OmicsResultsIntake'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ResultsIntake');
  END IF;

  SELECT c."ID" INTO v_contract_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ClinicalFieldContract' LIMIT 1;
  IF v_contract_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_contract_cls, 'disease_id', 'omics/ref/disease', 'int',
      '{"type": "integer", "x-goliath-relation": {"entity": "omics.disease", "class": "omics/Disease", "key": "disease_id"}}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_contract_cls, 'field_name', 'omics/meta/field_name', 'string',
      '{"type": "string", "maxLength": 128}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_contract_cls, 'data_type', 'omics/meta/contract_data_type', 'string',
      '{"type": "string", "enum": ["integer", "number", "string", "boolean"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_contract_cls, 'safe_harbor_category', 'omics/meta/safe_harbor_category', 'string',
      '{"type": "string", "enum": ["year_only", "age_capped_90", "state_or_coarser", "categorical", "numeric_measure", "not_allowed"]}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_contract_cls, 'required_by_study', 'omics/meta/bool', 'bool',
      '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_contract_cls, 'target_entity', 'omics/meta/target_entity', 'string',
      '{"type": "string", "maxLength": 20}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_contract_cls, 'target_column', 'omics/meta/target_column', 'string',
      '{"type": ["string", "null"], "maxLength": 128}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_contract_cls, 'is_active', 'omics/meta/bool', 'bool',
      '{"type": "boolean"}'::jsonb, true
    );
  END IF;

  SELECT c."ID" INTO v_intake_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ResultsIntake' LIMIT 1;
  IF v_intake_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_intake_cls, 'study_id', 'omics/ref/study', 'int',
      '{"type": "integer", "x-goliath-relation": {"class": "omics/Study", "key": "cfg_study_row_id"}}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_intake_cls, 'disease_id', 'omics/ref/disease', 'int',
      '{"type": "integer", "x-goliath-relation": {"entity": "omics.disease", "class": "omics/Disease", "key": "disease_id"}}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_intake_cls, 'batch_ref', 'omics/meta/batch_ref', 'string',
      '{"type": ["string", "null"], "maxLength": 128}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_intake_cls, 'decision', 'omics/meta/intake_decision', 'string',
      '{"type": "string", "enum": ["accepted", "refused"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_intake_cls, 'row_count', 'omics/meta/int', 'int',
      '{"type": "integer"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_intake_cls, 'accepted_count', 'omics/meta/int', 'int',
      '{"type": "integer"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_intake_cls, 'refused_count', 'omics/meta/int', 'int',
      '{"type": "integer"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_intake_cls, 'reason_codes', 'omics/meta/intake_reason_codes', 'array',
      '{"type": "array", "items": {"type": "string"}}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_intake_cls, 'recorded_at_utc', 'omics/meta/datetime', 'datetime',
      '{"type": "string", "format": "date-time"}'::jsonb, true
    );
  END IF;

  PERFORM set_config('goliath.meta_defer_view_refresh', 'off', true);
  IF v_parent_entity IS NOT NULL THEN
    PERFORM "Meta".sp_class_regenerate_views(v_parent_entity);
  END IF;
  PERFORM "Meta".sp_backfill_all_class_hierarchies();
END
$register_o7_classes$;

-- ---------------------------------------------------------------------------
-- 4. Read-only results intake gate ledger (counts & closed reason codes ONLY)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.results_intake_ledger (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  study_id integer NOT NULL,
  disease_id integer NOT NULL,
  batch_ref varchar(128) NULL,
  decision text NOT NULL CHECK (decision IN ('accepted', 'refused')),
  row_count integer NOT NULL CHECK (row_count >= 0),
  accepted_count integer NOT NULL CHECK (accepted_count >= 0),
  refused_count integer NOT NULL CHECK (refused_count >= 0),
  reason_codes text[] NOT NULL DEFAULT ARRAY[]::text[],
  actor_user_id integer NULL,
  recorded_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_omics_results_intake_ledger_study
  ON omics_clinical.results_intake_ledger (study_id, recorded_at_utc DESC);

COMMENT ON TABLE omics_clinical.results_intake_ledger IS
  'Append-only O7 results-tier intake gate ledger: counts and closed reason codes only, never raw clinical values.';

REVOKE ALL ON omics_clinical.results_intake_ledger FROM PUBLIC;

CREATE OR REPLACE FUNCTION omics_clinical.fn_results_intake_ledger_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  RAISE EXCEPTION 'omics_clinical.results_intake_ledger is append-only'
    USING ERRCODE = 'insufficient_privilege';
END;
$$;

DO $register_intake_ledger$
BEGIN
  IF to_regprocedure('portal.sp_ledger_register(text,regclass,text,text,text[])') IS NOT NULL THEN
    DROP TRIGGER IF EXISTS trg_results_intake_ledger_guard ON omics_clinical.results_intake_ledger;
    DROP TRIGGER IF EXISTS trg_results_intake_ledger_no_truncate ON omics_clinical.results_intake_ledger;
    PERFORM portal.sp_ledger_register(
      'omics_clinical.results_intake_ledger',
      'omics_clinical.results_intake_ledger'::regclass,
      'id',
      'GoliathOmics O7 results-tier intake gate ledger (counts and closed reason codes only)'
    );
  ELSE
    CREATE OR REPLACE TRIGGER trg_results_intake_ledger_guard
      BEFORE UPDATE OR DELETE ON omics_clinical.results_intake_ledger
      FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_results_intake_ledger_guard();
    CREATE OR REPLACE TRIGGER trg_results_intake_ledger_no_truncate
      BEFORE TRUNCATE ON omics_clinical.results_intake_ledger
      FOR EACH STATEMENT EXECUTE FUNCTION omics_clinical.fn_results_intake_ledger_guard();
  END IF;
END
$register_intake_ledger$;

-- ---------------------------------------------------------------------------
-- 5. Typed Safe Harbor results-tier table (no free-text clinical columns)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.results_clinical_record (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  study_id integer NOT NULL,
  disease_id integer NOT NULL REFERENCES portal."Diseases" ("ID") ON DELETE RESTRICT,
  subject_code varchar(64) NOT NULL CHECK (length(btrim(subject_code)) BETWEEN 1 AND 64),
  sample_code varchar(64) NOT NULL CHECK (length(btrim(sample_code)) BETWEEN 1 AND 64),
  collection_year smallint NULL CHECK (collection_year IS NULL OR collection_year BETWEEN 1900 AND 2100),
  age_at_collection smallint NULL CHECK (age_at_collection IS NULL OR age_at_collection BETWEEN 0 AND 90),
  state_or_region varchar(32) NULL CHECK (
    state_or_region IS NULL
    OR state_or_region ~ '^[A-Z]{2}$'
    OR state_or_region IN ('Northeast', 'Midwest', 'South', 'West', 'US', 'Non-US', 'Unknown')
  ),
  sex varchar(1) NULL CHECK (sex IS NULL OR sex IN ('M', 'F', 'O', 'U')),
  bmi double precision NULL CHECK (bmi IS NULL OR (bmi > 0 AND bmi < 150)),
  stage varchar(16) NULL CHECK (
    stage IS NULL
    OR stage IN ('0', 'I', 'IA', 'IB', 'II', 'IIA', 'IIB', 'III', 'IIIA', 'IIIB', 'IIIC', 'IV', 'IVA', 'IVB', 'Unknown')
  ),
  contracted_values jsonb NOT NULL DEFAULT '{}'::jsonb,
  intake_ledger_id bigint NOT NULL REFERENCES omics_clinical.results_intake_ledger (id) ON DELETE RESTRICT,
  recorded_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_omics_results_clinical_study_sample
  ON omics_clinical.results_clinical_record (study_id, sample_code);

-- Every write to results_clinical_record must reference an accepted Validate gate row.
CREATE OR REPLACE FUNCTION omics_clinical.fn_results_clinical_require_validated()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_decision text;
BEGIN
  SELECT l.decision INTO v_decision
  FROM omics_clinical.results_intake_ledger l
  WHERE l.id = NEW.intake_ledger_id
    AND l.study_id = NEW.study_id
    AND l.disease_id = NEW.disease_id;

  IF v_decision IS DISTINCT FROM 'accepted' THEN
    PERFORM portal.fn_semantic_raise('GS400', 'results_intake_validation_required');
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_results_clinical_require_validated ON omics_clinical.results_clinical_record;
CREATE TRIGGER trg_results_clinical_require_validated
  BEFORE INSERT OR UPDATE ON omics_clinical.results_clinical_record
  FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_results_clinical_require_validated();

-- ---------------------------------------------------------------------------
-- 6. Safe Harbor value validators & omics/ResultsIntake.Validate / WriteBatch
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.fn_results_value_looks_like_phi(p_text text)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  v text;
BEGIN
  IF p_text IS NULL THEN
    RETURN NULL;
  END IF;
  v := btrim(p_text);
  IF v = '' THEN
    RETURN NULL;
  END IF;

  -- Full date patterns (ISO, US, DMY, compact YYYYMMDD, month name + day)
  IF v ~ '(^|[^0-9])(19[0-9]{2}|20[0-9]{2})[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12][0-9]|3[01])([^0-9]|$)'
     OR v ~ '(^|[^0-9])(0?[1-9]|1[0-2])[-/.](0?[1-9]|[12][0-9]|3[01])[-/.](19[0-9]{2}|20[0-9]{2})([^0-9]|$)'
     OR v ~ '(^|[^0-9])(0?[1-9]|[12][0-9]|3[01])[-/.](0?[1-9]|1[0-2])[-/.](19[0-9]{2}|20[0-9]{2})([^0-9]|$)'
     OR v ~ '^(19[0-9]{2}|20[0-9]{2})(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])$'
     OR v ~* '(^|[^A-Za-z])(jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|jun(e)?|jul(y)?|aug(ust)?|sep(t|tember)?|oct(ober)?|nov(ember)?|dec(ember)?)[\s,./-]+[0-9]{1,2}([\s,./-]+[0-9]{2,4})?([^0-9]|$)' THEN
    RETURN 'full_date_not_allowed';
  END IF;

  -- Email, SSN, phone
  IF v ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$' THEN
    RETURN 'identifier_like_value_rejected';
  END IF;
  IF v ~ '(^|[^0-9])[0-9]{3}-[0-9]{2}-[0-9]{4}([^0-9]|$)' OR v ~ '^[0-9]{9}$' THEN
    RETURN 'identifier_like_value_rejected';
  END IF;
  IF v ~ '^(\+?1[-.\s]?)?\(?[0-9]{3}\)?[-.\s][0-9]{3}[-.\s][0-9]{4}$' OR v ~ '^\+[0-9]{10,15}$' THEN
    RETURN 'identifier_like_value_rejected';
  END IF;

  -- Personal name patterns ("Mr. Smith", "Doe, Jane", "Jane Doe")
  IF v ~* '^(mr|mrs|ms|miss|dr|prof)\.?\s+[A-Za-z]'
     OR v ~ '^[A-Za-z][A-Za-z''-]+,\s*[A-Za-z][A-Za-z''-]+'
     OR v ~ '^[A-Z][a-z''-]+(\s+[A-Z][a-z''-]+)+$' THEN
    RETURN 'identifier_like_value_rejected';
  END IF;

  -- MRN-like prefixes or 6+ consecutive digits (outside public archive accessions)
  IF v ~* '^mrn[-_:\s]*[0-9]+$'
     OR (v ~ '[0-9]{6,}' AND v !~ '(^|[-_])(SRR|ERR|DRR|ERS|SRS|SAMN|SAMEA|SAMD|SAME|PRJEB|PRJNA|PRJDA|GSM|GSE|HG|NA)[0-9]+([-_]|$)') THEN
    RETURN 'identifier_like_value_rejected';
  END IF;

  RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_results_check_field_value(
  p_category text,
  p_val jsonb
)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
SET search_path = omics_clinical, pg_temp
AS $$
DECLARE
  v_type text;
  v_text text;
  v_num numeric;
  v_phi text;
  v_states text[] := ARRAY[
    'AL','AK','AZ','AR','CA','CO','CT','DE','FL','GA','HI','ID','IL','IN','IA','KS','KY','LA','ME','MD',
    'MA','MI','MN','MS','MO','MT','NE','NV','NH','NJ','NM','NY','NC','ND','OH','OK','OR','PA','RI','SC',
    'SD','TN','TX','UT','VT','VA','WA','WV','WI','WY','DC','PR','VI','GU','AS','MP'
  ];
  v_regions text[] := ARRAY['Northeast', 'Midwest', 'South', 'West', 'US', 'Non-US', 'Unknown'];
BEGIN
  IF p_category = 'not_allowed' THEN
    RETURN 'field_not_allowed';
  END IF;

  IF p_val IS NULL OR jsonb_typeof(p_val) = 'null' THEN
    RETURN NULL;
  END IF;

  v_type := jsonb_typeof(p_val);

  IF p_category = 'year_only' THEN
    IF v_type = 'string' THEN
      v_text := btrim(p_val #>> '{}');
      IF v_text !~ '^[0-9]{4}$' THEN
        RETURN 'full_date_not_allowed';
      END IF;
      v_num := v_text::numeric;
    ELSIF v_type = 'number' THEN
      v_num := (p_val #>> '{}')::numeric;
      IF v_num <> trunc(v_num) THEN
        RETURN 'full_date_not_allowed';
      END IF;
    ELSE
      RETURN 'full_date_not_allowed';
    END IF;
    IF v_num < 1900 OR v_num > 2100 THEN
      RETURN 'year_out_of_range';
    END IF;
    RETURN NULL;
  END IF;

  IF p_category = 'age_capped_90' THEN
    IF v_type <> 'number' THEN
      RETURN 'age_invalid';
    END IF;
    v_num := (p_val #>> '{}')::numeric;
    IF v_num <> trunc(v_num) OR v_num < 0 THEN
      RETURN 'age_invalid';
    END IF;
    IF v_num > 90 THEN
      RETURN 'age_exceeds_safe_harbor_cap';
    END IF;
    RETURN NULL;
  END IF;

  IF p_category = 'state_or_coarser' THEN
    IF v_type <> 'string' THEN
      RETURN 'sub_state_location_not_allowed';
    END IF;
    v_text := btrim(p_val #>> '{}');
    IF v_text = ANY(v_states) OR v_text = ANY(v_regions) THEN
      RETURN NULL;
    END IF;
    RETURN 'sub_state_location_not_allowed';
  END IF;

  IF p_category = 'numeric_measure' THEN
    IF v_type <> 'number' THEN
      RETURN 'numeric_measure_invalid';
    END IF;
    RETURN NULL;
  END IF;

  IF p_category = 'categorical' THEN
    IF v_type = 'boolean' THEN
      RETURN NULL;
    END IF;
    IF v_type <> 'string' THEN
      RETURN 'categorical_value_invalid';
    END IF;
    v_text := btrim(p_val #>> '{}');
    IF length(v_text) = 0 OR length(v_text) > 64 THEN
      RETURN 'categorical_value_invalid';
    END IF;
    v_phi := omics_clinical.fn_results_value_looks_like_phi(v_text);
    IF v_phi IS NOT NULL THEN
      RETURN v_phi;
    END IF;
    RETURN NULL;
  END IF;

  RETURN 'field_not_allowed';
END;
$$;

-- omics/ResultsIntake.Validate: whole-batch Safe Harbor validator + value-free ledger logging.
CREATE OR REPLACE FUNCTION omics_clinical.sp_results_intake_validate(
  p_study_id integer,
  p_disease_id integer,
  p_rows jsonb,
  p_batch_ref text DEFAULT NULL,
  p_actor_user_id integer DEFAULT NULL
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_row_count integer := 0;
  v_reasons text[] := ARRAY[]::text[];
  v_row jsonb;
  v_key text;
  v_val jsonb;
  v_cat text;
  v_err text;
  v_code_err text;
  v_req record;
  v_ledger_id bigint;
  v_decision text;
  v_accepted integer;
  v_refused integer;
BEGIN
  IF p_study_id IS NULL OR p_disease_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS400', 'study_id_and_disease_id_required');
  END IF;

  IF p_rows IS NULL OR jsonb_typeof(p_rows) <> 'array' THEN
    v_reasons := array_append(v_reasons, 'batch_payload_not_array');
  ELSE
    v_row_count := jsonb_array_length(p_rows);
    IF v_row_count = 0 THEN
      v_reasons := array_append(v_reasons, 'batch_empty');
    END IF;
  END IF;

  IF v_row_count > 0 THEN
    FOR v_row IN SELECT value FROM jsonb_array_elements(p_rows)
    LOOP
      IF jsonb_typeof(v_row) <> 'object' THEN
        v_reasons := array_append(v_reasons, 'row_not_object');
        CONTINUE;
      END IF;

      -- Check subject_code and sample_code via O22 identifier rules when present.
      FOR v_key IN SELECT unnest(ARRAY['subject_code', 'sample_code'])
      LOOP
        IF v_row ? v_key THEN
          IF jsonb_typeof(v_row -> v_key) <> 'string' THEN
            v_reasons := array_append(v_reasons, 'identifier_like_value_rejected');
          ELSE
            v_code_err := omics_clinical.fn_check_identifier_code(
              v_row ->> v_key,
              CASE WHEN v_key = 'subject_code' THEN 'patient_code' ELSE 'sample_code' END,
              NULL
            );
            IF v_code_err IS NOT NULL THEN
              v_reasons := array_append(v_reasons, 'identifier_like_value_rejected');
            END IF;
          END IF;
        END IF;
      END LOOP;

      -- Check every field required by the disease contract.
      FOR v_req IN
        SELECT c."FieldName" AS fname
        FROM portal."DiseaseFieldContract" c
        WHERE c."DiseaseID" = p_disease_id
          AND c."IsActive" = true
          AND c."RequiredByStudy" = true
      LOOP
        IF NOT (v_row ? v_req.fname) OR jsonb_typeof(v_row -> v_req.fname) = 'null' THEN
          v_reasons := array_append(v_reasons, 'required_field_missing');
        END IF;
      END LOOP;

      -- Validate every clinical field present in the row.
      FOR v_key, v_val IN SELECT key, value FROM jsonb_each(v_row)
      LOOP
        CONTINUE WHEN v_key IN ('subject_code', 'sample_code');

        SELECT c."SafeHarborCategory" INTO v_cat
        FROM portal."DiseaseFieldContract" c
        WHERE c."DiseaseID" = p_disease_id
          AND c."FieldName" = v_key
          AND c."IsActive" = true
        LIMIT 1;

        IF v_cat IS NULL THEN
          -- Built-in Safe Harbor categories for canonical typed columns if not overridden by contract.
          v_cat := CASE v_key
            WHEN 'collection_year' THEN 'year_only'
            WHEN 'age_at_collection' THEN 'age_capped_90'
            WHEN 'age' THEN 'age_capped_90'
            WHEN 'state_or_region' THEN 'state_or_coarser'
            WHEN 'sex' THEN 'categorical'
            WHEN 'stage' THEN 'categorical'
            WHEN 'bmi' THEN 'numeric_measure'
            ELSE NULL
          END;
        END IF;

        IF v_cat IS NULL THEN
          v_reasons := array_append(v_reasons, 'uncontracted_field');
          CONTINUE;
        END IF;

        v_err := omics_clinical.fn_results_check_field_value(v_cat, v_val);
        IF v_err IS NOT NULL THEN
          v_reasons := array_append(v_reasons, v_err);
        END IF;
      END LOOP;
    END LOOP;
  END IF;

  -- Deduplicate closed reason codes deterministically.
  SELECT COALESCE(array_agg(DISTINCT r ORDER BY r), ARRAY[]::text[])
  INTO v_reasons
  FROM unnest(v_reasons) AS r;

  IF cardinality(v_reasons) = 0 THEN
    v_decision := 'accepted';
    v_accepted := v_row_count;
    v_refused := 0;
  ELSE
    v_decision := 'refused';
    v_accepted := 0;
    v_refused := v_row_count;
  END IF;

  INSERT INTO omics_clinical.results_intake_ledger (
    study_id,
    disease_id,
    batch_ref,
    decision,
    row_count,
    accepted_count,
    refused_count,
    reason_codes,
    actor_user_id
  ) VALUES (
    p_study_id,
    p_disease_id,
    NULLIF(btrim(COALESCE(p_batch_ref, '')), ''),
    v_decision,
    v_row_count,
    v_accepted,
    v_refused,
    v_reasons,
    COALESCE(p_actor_user_id, omics_clinical.fn_setting_int('goliath.actor_user_id'))
  )
  RETURNING id INTO v_ledger_id;

  RETURN jsonb_build_object(
    'accepted', v_decision = 'accepted',
    'decision', v_decision,
    'row_count', v_row_count,
    'accepted_count', v_accepted,
    'refused_count', v_refused,
    'reason_codes', to_jsonb(v_reasons),
    'ledger_id', v_ledger_id
  );
END;
$$;

-- Write a validated batch into omics_clinical.results_clinical_record (whole-batch refusal on failure).
CREATE OR REPLACE FUNCTION omics_clinical.sp_results_intake_write(
  p_study_id integer,
  p_disease_id integer,
  p_rows jsonb,
  p_batch_ref text DEFAULT NULL,
  p_actor_user_id integer DEFAULT NULL
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_res jsonb;
  v_ledger_id bigint;
  v_row jsonb;
  v_extra jsonb;
  v_written integer := 0;
BEGIN
  v_res := omics_clinical.sp_results_intake_validate(
    p_study_id, p_disease_id, p_rows, p_batch_ref, p_actor_user_id
  );

  IF NOT COALESCE((v_res->>'accepted')::boolean, false) THEN
    RETURN v_res || jsonb_build_object('written_count', 0);
  END IF;

  v_ledger_id := (v_res->>'ledger_id')::bigint;

  FOR v_row IN SELECT value FROM jsonb_array_elements(p_rows)
  LOOP
    v_extra := v_row - ARRAY[
      'subject_code', 'sample_code', 'collection_year',
      'age_at_collection', 'age', 'state_or_region', 'sex', 'bmi', 'stage'
    ];
    INSERT INTO omics_clinical.results_clinical_record (
      study_id,
      disease_id,
      subject_code,
      sample_code,
      collection_year,
      age_at_collection,
      state_or_region,
      sex,
      bmi,
      stage,
      contracted_values,
      intake_ledger_id
    ) VALUES (
      p_study_id,
      p_disease_id,
      COALESCE(NULLIF(btrim(v_row->>'subject_code'), ''), 'UNSPECIFIED'),
      COALESCE(NULLIF(btrim(v_row->>'sample_code'), ''), 'UNSPECIFIED'),
      NULLIF(btrim(COALESCE(v_row->>'collection_year', '')), '')::smallint,
      NULLIF(btrim(COALESCE(v_row->>'age_at_collection', v_row->>'age', '')), '')::smallint,
      NULLIF(btrim(COALESCE(v_row->>'state_or_region', '')), ''),
      NULLIF(btrim(COALESCE(v_row->>'sex', '')), ''),
      NULLIF(btrim(COALESCE(v_row->>'bmi', '')), '')::double precision,
      NULLIF(btrim(COALESCE(v_row->>'stage', '')), ''),
      COALESCE(v_extra, '{}'::jsonb),
      v_ledger_id
    );
    v_written := v_written + 1;
  END LOOP;

  RETURN v_res || jsonb_build_object('written_count', v_written);
END;
$$;

-- Register Meta methods on omics/ResultsIntake (ImplKind = 'sql').
DO $register_o7_methods$
DECLARE
  v_intake_cls integer;
BEGIN
  SELECT c."ID" INTO v_intake_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ResultsIntake' LIMIT 1;
  IF v_intake_cls IS NOT NULL THEN
    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    VALUES
      (
        v_intake_cls,
        'Validate',
        'Validate a clinical results batch against DiseaseFieldContract and Safe Harbor rules, refusing whole batch on any failure and logging counts/reasons only (O7).',
        'sql',
        'omics_clinical.sp_results_intake_validate',
        false
      ),
      (
        v_intake_cls,
        'WriteBatch',
        'Validate via ResultsIntake.Validate and persist accepted Safe Harbor clinical results rows (O7).',
        'sql',
        'omics_clinical.sp_results_intake_write',
        false
      )
    ON CONFLICT ("ClassID", "Name") DO UPDATE SET
      "Description" = EXCLUDED."Description",
      "ImplKind" = EXCLUDED."ImplKind",
      "ImplRef" = EXCLUDED."ImplRef",
      "IsAbstract" = EXCLUDED."IsAbstract";
  END IF;
END
$register_o7_methods$;
