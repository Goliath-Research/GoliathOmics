-- 36_omics_restricted_source_columns.sql
--
-- PR-A (HIPAA O11 / G1 completion — source-table encryption enforcement):
--   * Add non-restricted `portal."Patients"."PublicIndividualID"` and `omics/Patient.public_individual_id`
--     for public archive individual IDs (e.g. 1000 Genomes / IGSR `HG00621`), keeping
--     `external_id` strictly for restricted subject identifiers encrypted via GoliathApp G1.
--   * Exclude `ExternalID` (alongside `YearBorn`) from `omics_clinical.record_history` so no new
--     history rows ever capture plaintext `ExternalID` (existing history rows are untouched here).
--   * Install fail-closed BEFORE INSERT OR UPDATE trigger `trg_patients_forbid_plaintext_restricted`
--     on `portal."Patients"` refusing any plaintext write to `"ExternalID"` or `"YearBorn"` while
--     still allowing migration updates that clear legacy values to NULL.
--   * Update `omics_clinical.sp_meta_mirror_patient` to mirror `public_individual_id` and preserve
--     existing `$goliath_enc=v1` AES-256-GCM ciphertext envelopes on `external_id` and `year_born`
--     rather than clobbering them with NULL during non-restricted updates.
--   * Update `omics_clinical.v_patient`, `fn_semantic_patient_list`, `fn_semantic_patient_create`,
--     and `fn_semantic_patient_update` so SQL semantic read paths never expose legacy plaintext
--     `ExternalID`/`YearBorn` and SQL semantic write paths fail closed if `external_id` or
--     `year_born` is supplied (requiring the GoliathApp G1 encrypted Meta write path).
--
-- All timestamps are UTC timestamptz.
-- Idempotent: safe to re-run after GoliathApp apply_schema.sh and files 01-35.

SET client_min_messages = warning;

CREATE SCHEMA IF NOT EXISTS omics_clinical;

-- ---------------------------------------------------------------------------
-- 1. Public archive individual ID column on portal."Patients"
-- ---------------------------------------------------------------------------
ALTER TABLE portal."Patients"
  ADD COLUMN IF NOT EXISTS "PublicIndividualID" varchar(64) NULL;

CREATE INDEX IF NOT EXISTS ix_portal_patients_public_individual_id
  ON portal."Patients" ("PublicIndividualID")
  WHERE "PublicIndividualID" IS NOT NULL;

COMMENT ON COLUMN portal."Patients"."PublicIndividualID" IS
  'Non-restricted public archive individual identifier (e.g. 1000 Genomes / IGSR HG00621). Separate from restricted ExternalID.';

COMMENT ON COLUMN portal."Patients"."ExternalID" IS
  'Retired legacy plaintext column for restricted external_id; writes are refused by trg_patients_forbid_plaintext_restricted. Authoritative ciphertext lives in Meta omics/Patient.external_id via GoliathApp G1.';

COMMENT ON COLUMN portal."Patients"."YearBorn" IS
  'Retired legacy plaintext column for restricted year_born; writes are refused by trg_patients_forbid_plaintext_restricted. Authoritative ciphertext lives in Meta omics/Patient.year_born via GoliathApp G1.';

-- ---------------------------------------------------------------------------
-- 2. Register omics/Patient.public_individual_id Meta field (Sensitivity='none')
--    and reaffirm restricted sensitivity on external_id and year_born
-- ---------------------------------------------------------------------------
DO $register_public_individual_id_field$
DECLARE
  v_pat_cls integer;
  v_has_sensitivity boolean;
BEGIN
  SELECT c."ID" INTO v_pat_cls
  FROM "Meta"."Classes" c
  WHERE c."Name" = 'omics/Patient'
  LIMIT 1;

  IF v_pat_cls IS NULL THEN
    RETURN;
  END IF;

  PERFORM set_config('goliath.meta_defer_view_refresh', 'on', true);

  PERFORM omics_clinical.sp_meta_upsert_class_field(
    v_pat_cls,
    'public_individual_id',
    'omics/meta/string',
    'string',
    '{"type": ["string", "null"]}'::jsonb,
    false
  );

  UPDATE "Meta"."Fields" f
  SET "Description" = 'Non-restricted public archive individual identifier (e.g. 1000 Genomes / IGSR HG00621), kept separate from restricted external_id.'
  WHERE f."ClassID" = v_pat_cls
    AND f."Name" = 'public_individual_id';

  SELECT EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = 'Meta'
      AND table_name = 'Fields'
      AND column_name = 'Sensitivity'
  ) INTO v_has_sensitivity;

  IF v_has_sensitivity THEN
    UPDATE "Meta"."Fields" f
    SET "Sensitivity" = 'none'
    WHERE f."ClassID" = v_pat_cls
      AND f."Name" = 'public_individual_id'
      AND f."Sensitivity" IS DISTINCT FROM 'none';

    UPDATE "Meta"."Fields" f
    SET "Sensitivity" = 'restricted'
    WHERE f."ClassID" = v_pat_cls
      AND f."Name" IN ('external_id', 'year_born')
      AND f."Sensitivity" IS DISTINCT FROM 'restricted';
  END IF;

  PERFORM set_config('goliath.meta_defer_view_refresh', 'off', true);
  PERFORM "Meta".sp_backfill_all_class_hierarchies();
END
$register_public_individual_id_field$;

-- ---------------------------------------------------------------------------
-- 3. Exclude ExternalID alongside YearBorn from future record_history rows
--    (existing history rows are NOT deleted or modified in this migration)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.fn_record_history_tier1_columns()
RETURNS TABLE (table_name text, excluded_columns text[])
LANGUAGE sql
IMMUTABLE
SET search_path = pg_catalog, pg_temp
AS $$
  VALUES
    ('portal.Patients'::text, ARRAY['YearBorn', 'ExternalID']::text[]),
    ('portal.Samples'::text, ARRAY['Height', 'Weight']::text[]),
    ('portal.SampleImportRow'::text, ARRAY['RawJson', 'CanonicalJson', 'ErrorsJson', 'ConflictsJson']::text[]),
    ('portal.SampleImportBatch'::text, ARRAY['FileName', 'MappingJson']::text[]);
$$;

-- ---------------------------------------------------------------------------
-- 4. Extend O22 identifier validation to cover public_individual_id
-- ---------------------------------------------------------------------------
DO $upgrade_rejection_log_entity_kind$
DECLARE
  v_con record;
BEGIN
  IF to_regclass('omics_clinical.identifier_code_rejection_log') IS NULL THEN
    RETURN;
  END IF;

  FOR v_con IN
    SELECT c.conname
    FROM pg_constraint c
    WHERE c.conrelid = 'omics_clinical.identifier_code_rejection_log'::regclass
      AND c.contype = 'c'
      AND pg_get_constraintdef(c.oid) LIKE '%entity_kind%'
      AND pg_get_constraintdef(c.oid) NOT LIKE '%public_individual_id%'
  LOOP
    EXECUTE format('ALTER TABLE omics_clinical.identifier_code_rejection_log DROP CONSTRAINT %I', v_con.conname);
  END LOOP;

  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint c
    WHERE c.conrelid = 'omics_clinical.identifier_code_rejection_log'::regclass
      AND c.contype = 'c'
      AND pg_get_constraintdef(c.oid) LIKE '%public_individual_id%'
  ) THEN
    ALTER TABLE omics_clinical.identifier_code_rejection_log
      ADD CONSTRAINT ck_identifier_code_rejection_log_entity_kind
      CHECK (entity_kind IN ('patient_code', 'external_id', 'sample_code', 'public_individual_id'));
  END IF;
END
$upgrade_rejection_log_entity_kind$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_check_identifier_code(
  p_value text,
  p_entity_kind text DEFAULT 'patient_code',
  p_institution_id integer DEFAULT NULL
)
RETURNS text
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_trimmed text;
  v_policy omics_clinical.institution_code_policy%ROWTYPE;
  v_has_policy boolean := false;
BEGIN
  IF p_value IS NULL OR btrim(p_value) = '' THEN
    RETURN 'reject_empty';
  END IF;

  v_trimmed := btrim(p_value);

  IF p_institution_id IS NOT NULL THEN
    SELECT * INTO v_policy
    FROM omics_clinical.institution_code_policy
    WHERE institution_id = p_institution_id;
    v_has_policy := FOUND;
  END IF;

  IF p_entity_kind = 'external_id' AND v_has_policy AND v_policy.external_id_purpose = 'not_used' THEN
    RETURN 'reject_external_id_not_used';
  END IF;

  -- Email address
  IF v_trimmed ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$' THEN
    RETURN 'reject_email';
  END IF;

  -- SSN (dashed or 9-digit compact)
  IF v_trimmed ~ '(^|[^0-9])[0-9]{3}-[0-9]{2}-[0-9]{4}([^0-9]|$)' OR v_trimmed ~ '^[0-9]{9}$' THEN
    RETURN 'reject_ssn';
  END IF;

  -- Phone number
  IF v_trimmed ~ '^(\+?1[-.\s]?)?\(?[0-9]{3}\)?[-.\s][0-9]{3}[-.\s][0-9]{4}$'
     OR v_trimmed ~ '^\+[0-9]{10,15}$' THEN
    RETURN 'reject_phone';
  END IF;

  -- Dates in common formats (ISO, US, DMY, compact YYYYMMDD, month names)
  IF v_trimmed ~ '(^|[^0-9])(19[0-9]{2}|20[0-9]{2})[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12][0-9]|3[01])([^0-9]|$)'
     OR v_trimmed ~ '(^|[^0-9])(0?[1-9]|1[0-2])[-/.](0?[1-9]|[12][0-9]|3[01])[-/.](19[0-9]{2}|20[0-9]{2})([^0-9]|$)'
     OR v_trimmed ~ '(^|[^0-9])(0?[1-9]|[12][0-9]|3[01])[-/.](0?[1-9]|1[0-2])[-/.](19[0-9]{2}|20[0-9]{2})([^0-9]|$)'
     OR v_trimmed ~ '^(19[0-9]{2}|20[0-9]{2})(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])$'
     OR v_trimmed ~* '(^|[^A-Za-z])(jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|jun(e)?|jul(y)?|aug(ust)?|sep(t|tember)?|oct(ober)?|nov(ember)?|dec(ember)?)[\s,./-]+[0-9]{1,2}([\s,./-]+[0-9]{2,4})?([^0-9]|$)' THEN
    RETURN 'reject_date';
  END IF;

  -- Personal name patterns (titles, "Last, First", multi-word alphabetic names)
  IF v_trimmed ~* '^(mr|mrs|ms|miss|dr|prof)\.?\s+[A-Za-z]'
     OR v_trimmed ~ '^[A-Za-z][A-Za-z''\-]+,\s*[A-Za-z][A-Za-z''\-]'
     OR v_trimmed ~ '^[A-Za-z][A-Za-z''\-]+(\s+[A-Za-z][A-Za-z''\-.]+)+$' THEN
    RETURN 'reject_personal_name';
  END IF;

  -- Disallow surrounding whitespace, path traversal, slashes, or non-code characters
  IF v_trimmed <> p_value
     OR strpos(v_trimmed, '..') > 0
     OR strpos(v_trimmed, '/') > 0
     OR strpos(v_trimmed, '\') > 0
     OR v_trimmed !~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$' THEN
    RETURN 'reject_invalid_chars';
  END IF;

  -- MRN prefix or long digit runs (excluding known public archive accessions)
  IF v_trimmed ~* '^mrn[-_:\s]*[0-9]+$' THEN
    RETURN 'reject_mrn_digit_run';
  END IF;

  IF v_trimmed ~ '^[0-9]{6,}$' THEN
    RETURN 'reject_mrn_digit_run';
  END IF;

  IF v_trimmed ~ '[0-9]{6,}'
     AND v_trimmed !~ '(^|[-_])(SRR|ERR|DRR|ERS|SRS|SAMN|SAMEA|SAMD|SAME|PRJEB|PRJNA|PRJDA|GSM|GSE|HG|NA)[0-9]+([-_]|$)' THEN
    RETURN 'reject_mrn_digit_run';
  END IF;

  -- Public archive individual identifiers must match a recognized public archive accession pattern.
  IF p_entity_kind = 'public_individual_id' THEN
    IF v_trimmed !~ '^(SRR|ERR|DRR|ERS|SRS|SAMN|SAMEA|SAMD|SAME|PRJEB|PRJNA|PRJDA|GSM|GSE|HG|NA)[0-9]+$' THEN
      RETURN 'reject_pattern_mismatch';
    END IF;
    RETURN NULL;
  END IF;

  -- Institution-level typed pattern & length checks (O22)
  IF v_has_policy THEN
    IF p_entity_kind = 'external_id' AND v_policy.external_id_purpose = 'public_archive_accession' THEN
      IF v_trimmed !~ '^(SRR|ERR|DRR|ERS|SRS|SAMN|SAMEA|SAMD|SAME|PRJEB|PRJNA|PRJDA|GSM|GSE|HG|NA)[0-9]+$' THEN
        RETURN 'reject_pattern_mismatch';
      END IF;
    ELSIF p_entity_kind = 'patient_code' THEN
      IF v_policy.patient_code_min_length IS NOT NULL AND length(v_trimmed) < v_policy.patient_code_min_length THEN
        RETURN 'reject_pattern_mismatch';
      END IF;
      IF v_policy.patient_code_max_length IS NOT NULL AND length(v_trimmed) > v_policy.patient_code_max_length THEN
        RETURN 'reject_pattern_mismatch';
      END IF;
      IF v_policy.patient_code_pattern = 'prefix_base32'
         AND v_trimmed !~ '^[A-Z]{2,6}-[0-9A-HJKMNP-TV-Z]{4,32}(-[0-9A-HJKMNP-TV-Z]{1,16})*$' THEN
        RETURN 'reject_pattern_mismatch';
      ELSIF v_policy.patient_code_pattern = 'prefix_alnum'
         AND v_trimmed !~ '^[A-Z]{2,6}-[A-Z0-9]{4,32}(-[A-Z0-9]{1,16})*$' THEN
        RETURN 'reject_pattern_mismatch';
      ELSIF v_policy.patient_code_pattern = 'public_archive_accession'
         AND v_trimmed !~ '^(SRR|ERR|DRR|ERS|SRS|SAMN|SAMEA|SAMD|SAME|PRJEB|PRJNA|PRJDA|GSM|GSE|HG|NA)[0-9]+$' THEN
        RETURN 'reject_pattern_mismatch';
      ELSIF v_policy.patient_code_pattern = 'institution_alnum'
         AND length(v_trimmed) < 4 THEN
        RETURN 'reject_pattern_mismatch';
      END IF;
    END IF;
  END IF;

  RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_audit_existing_patient_codes()
RETURNS TABLE (
  patient_id integer,
  field_name text,
  rule_hit text
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
  SELECT p."ID" AS patient_id, 'name'::text AS field_name,
         omics_clinical.fn_check_identifier_code(p."Name", 'patient_code', p."InstitutionID") AS rule_hit
  FROM portal."Patients" p
  WHERE omics_clinical.fn_check_identifier_code(p."Name", 'patient_code', p."InstitutionID") IS NOT NULL
  UNION ALL
  SELECT p."ID" AS patient_id, 'public_individual_id'::text AS field_name,
         omics_clinical.fn_check_identifier_code(p."PublicIndividualID", 'public_individual_id', p."InstitutionID") AS rule_hit
  FROM portal."Patients" p
  WHERE p."PublicIndividualID" IS NOT NULL
    AND btrim(p."PublicIndividualID") <> ''
    AND omics_clinical.fn_check_identifier_code(p."PublicIndividualID", 'public_individual_id', p."InstitutionID") IS NOT NULL
  UNION ALL
  SELECT p."ID" AS patient_id, 'external_id'::text AS field_name,
         omics_clinical.fn_check_identifier_code(p."ExternalID", 'external_id', p."InstitutionID") AS rule_hit
  FROM portal."Patients" p
  WHERE p."ExternalID" IS NOT NULL
    AND btrim(p."ExternalID") <> ''
    AND omics_clinical.fn_check_identifier_code(p."ExternalID", 'external_id', p."InstitutionID") IS NOT NULL
  ORDER BY 1, 2;
$$;

-- ---------------------------------------------------------------------------
-- 5. Fail-closed DB trigger refusing plaintext writes to Patients.ExternalID / YearBorn
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.fn_patients_forbid_plaintext_restricted()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = omics_clinical, portal, pg_catalog, pg_temp
AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW."ExternalID" IS NOT NULL THEN
      PERFORM portal.fn_semantic_raise(
        'GS400',
        'restricted_plaintext_forbidden: portal."Patients"."ExternalID" cannot store plaintext; write encrypted external_id via GoliathApp G1 Meta path (or use PublicIndividualID for public archive ids)'
      );
    END IF;
    IF NEW."YearBorn" IS NOT NULL THEN
      PERFORM portal.fn_semantic_raise(
        'GS400',
        'restricted_plaintext_forbidden: portal."Patients"."YearBorn" cannot store plaintext; write encrypted year_born via GoliathApp G1 Meta path'
      );
    END IF;
  ELSIF TG_OP = 'UPDATE' THEN
    IF NEW."ExternalID" IS NOT NULL AND NEW."ExternalID" IS DISTINCT FROM OLD."ExternalID" THEN
      PERFORM portal.fn_semantic_raise(
        'GS400',
        'restricted_plaintext_forbidden: portal."Patients"."ExternalID" cannot store plaintext; write encrypted external_id via GoliathApp G1 Meta path (or use PublicIndividualID for public archive ids)'
      );
    END IF;
    IF NEW."YearBorn" IS NOT NULL AND NEW."YearBorn" IS DISTINCT FROM OLD."YearBorn" THEN
      PERFORM portal.fn_semantic_raise(
        'GS400',
        'restricted_plaintext_forbidden: portal."Patients"."YearBorn" cannot store plaintext; write encrypted year_born via GoliathApp G1 Meta path'
      );
    END IF;
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_patients_forbid_plaintext_restricted ON portal."Patients";
CREATE TRIGGER trg_patients_forbid_plaintext_restricted
  BEFORE INSERT OR UPDATE ON portal."Patients"
  FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_patients_forbid_plaintext_restricted();

-- ---------------------------------------------------------------------------
-- 6. Meta mirror: mirror public_individual_id and preserve existing G1 ciphertext
--    envelopes on external_id and year_born (never write plaintext, never wipe ciphertext)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.sp_meta_mirror_patient(p_patient_id integer)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
AS $$
DECLARE
  v_class_id integer;
  v_row portal."Patients"%ROWTYPE;
  v_validated_code text;
  v_existing_data jsonb;
  v_year_born jsonb := 'null'::jsonb;
  v_external_id jsonb := 'null'::jsonb;
  v_has_public_id_field boolean := false;
  v_payload jsonb;
  v_obj_id integer;
BEGIN
  v_class_id := omics_clinical.fn_meta_registry_class_id('patient');
  SELECT * INTO v_row FROM portal."Patients" WHERE "ID" = p_patient_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'patient % not found', p_patient_id;
  END IF;

  -- O22: Label for omics/Patient is set from the validated Patient Code only.
  v_validated_code := omics_clinical.fn_validate_identifier_code(
    v_row."Name", 'patient_code', v_row."InstitutionID", NULL
  );

  -- Preserve existing $goliath_enc=v1 AES-256-GCM envelopes on restricted fields so
  -- non-restricted mirror updates never overwrite ciphertext with NULL or plaintext.
  IF v_row."MetaObjectID" IS NOT NULL THEN
    SELECT v."Data" INTO v_existing_data
    FROM "Meta"."ObjValues" v
    WHERE v."ObjID" = v_row."MetaObjectID"
      AND v."ClassID" = v_class_id;

    IF v_existing_data IS NOT NULL THEN
      IF jsonb_typeof(v_existing_data -> 'year_born') = 'object'
         AND COALESCE((v_existing_data -> 'year_born') ->> '$goliath_enc', '') = 'v1'
         AND COALESCE((v_existing_data -> 'year_born') ->> 'alg', '') = 'AES-256-GCM'
         AND NULLIF(btrim(COALESCE((v_existing_data -> 'year_born') ->> 'data_key_id', '')), '') IS NOT NULL THEN
        v_year_born := v_existing_data -> 'year_born';
      END IF;

      IF jsonb_typeof(v_existing_data -> 'external_id') = 'object'
         AND COALESCE((v_existing_data -> 'external_id') ->> '$goliath_enc', '') = 'v1'
         AND COALESCE((v_existing_data -> 'external_id') ->> 'alg', '') = 'AES-256-GCM'
         AND NULLIF(btrim(COALESCE((v_existing_data -> 'external_id') ->> 'data_key_id', '')), '') IS NOT NULL THEN
        v_external_id := v_existing_data -> 'external_id';
      END IF;
    END IF;
  END IF;

  v_payload := jsonb_build_object(
    'Label', v_validated_code,
    'legacy_patient_id', v_row."ID",
    'institution_id', v_row."InstitutionID",
    'name', v_validated_code,
    'sex', v_row."Sex",
    'year_born', v_year_born,
    'race', v_row."Race",
    'ethnicity', v_row."Ethnicity",
    'external_id', v_external_id
  );

  SELECT EXISTS (
    SELECT 1
    FROM "Meta"."Fields" f
    WHERE f."ClassID" = v_class_id
      AND f."Name" = 'public_individual_id'
  ) INTO v_has_public_id_field;

  IF v_has_public_id_field THEN
    v_payload := v_payload || jsonb_build_object('public_individual_id', v_row."PublicIndividualID");
  END IF;

  IF v_row."MetaObjectID" IS NULL THEN
    v_obj_id := "Meta".sp_obj_insert(v_class_id, v_payload);
    UPDATE portal."Patients" SET "MetaObjectID" = v_obj_id WHERE "ID" = p_patient_id;
  ELSE
    PERFORM "Meta".sp_obj_update(v_row."MetaObjectID", v_payload);
    v_obj_id := v_row."MetaObjectID";
  END IF;
  RETURN v_obj_id;
END;
$$;

-- ---------------------------------------------------------------------------
-- 7. Semantic read/write functions: mask legacy restricted columns on reads
--    and fail closed on SQL writes attempting plaintext restricted fields
-- ---------------------------------------------------------------------------
-- Keep exact 8-column signature of omics_clinical.v_patient so re-applying
-- 08_omics_semantic_mvp.sql never fails on column drop, while masking legacy columns.
CREATE OR REPLACE VIEW omics_clinical.v_patient AS
SELECT
  p."ID" AS patient_id,
  p."Name"::text AS name,
  p."InstitutionID" AS institution_id,
  p."Sex"::text AS sex,
  NULL::integer AS year_born,
  p."Race"::text AS race,
  p."Ethnicity"::text AS ethnicity,
  NULL::text AS external_id
FROM portal."Patients" p;

DROP FUNCTION IF EXISTS omics_clinical.fn_semantic_patient_list(integer, jsonb, integer);

CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_patient_list(
  p_user_id integer,
  p_params jsonb,
  p_limit integer
)
RETURNS TABLE (
  patient_id integer,
  name text,
  institution_id integer,
  sex text,
  year_born integer,
  race text,
  ethnicity text,
  external_id text,
  meta_object_id integer,
  public_individual_id text
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_institution_id integer;
  v_public_individual_id text;
  v_lim integer;
BEGIN
  IF p_user_id IS NULL THEN
    RETURN;
  END IF;
  v_institution_id := NULLIF(p_params->>'institution_id', '')::integer;
  v_public_individual_id := NULLIF(btrim(COALESCE(p_params->>'public_individual_id', '')), '');
  v_lim := GREATEST(0, COALESCE(p_limit, 500));
  RETURN QUERY
  SELECT
    r.patient_id,
    r.name,
    r.institution_id,
    r.sex,
    r.year_born,
    r.race,
    r.ethnicity,
    r.external_id,
    r.meta_object_id,
    r.public_individual_id
  FROM (
    SELECT
      p."ID" AS patient_id,
      p."Name"::text AS name,
      omics_clinical.fn_resolve_institution_meta_id(p."InstitutionID") AS institution_id,
      p."Sex"::text AS sex,
      NULL::integer AS year_born,
      p."Race"::text AS race,
      p."Ethnicity"::text AS ethnicity,
      NULL::text AS external_id,
      p."MetaObjectID" AS meta_object_id,
      p."PublicIndividualID"::text AS public_individual_id
    FROM portal."Patients" p
  ) r
  WHERE (v_institution_id IS NULL OR r.institution_id = v_institution_id)
    AND (v_public_individual_id IS NULL OR r.public_individual_id = v_public_individual_id)
  ORDER BY r.patient_id
  LIMIT v_lim;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_patient_create(
  p_user_id integer,
  p_payload jsonb
)
RETURNS portal.omics_patient_row
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_institution_id integer;
  v_name text;
  v_public_individual_id text;
  v_id integer;
  v_row portal.omics_patient_row;
BEGIN
  IF p_user_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS401', 'user required');
  END IF;

  -- Fail closed: SQL semantic create has no KEK/data key and must refuse plaintext restricted fields.
  IF (p_payload ? 'external_id')
     AND jsonb_typeof(p_payload -> 'external_id') <> 'null'
     AND NULLIF(btrim(p_payload ->> 'external_id'), '') IS NOT NULL THEN
    PERFORM portal.fn_semantic_raise(
      'GS400',
      'restricted_field_requires_g1_encryption: external_id cannot be written through SQL semantic create; use GoliathApp G1 encrypted Meta path (or public_individual_id for public archive ids)'
    );
  END IF;

  IF (p_payload ? 'year_born')
     AND jsonb_typeof(p_payload -> 'year_born') <> 'null'
     AND NULLIF(btrim(p_payload ->> 'year_born'), '') IS NOT NULL THEN
    PERFORM portal.fn_semantic_raise(
      'GS400',
      'restricted_field_requires_g1_encryption: year_born cannot be written through SQL semantic create; use GoliathApp G1 encrypted Meta path'
    );
  END IF;

  v_institution_id := NULLIF(p_payload->>'institution_id', '')::integer;

  -- O23: Institution must have an active code randomness attestation before patient creation.
  IF v_institution_id IS NOT NULL
     AND NOT omics_clinical.fn_institution_has_active_code_attestation(v_institution_id) THEN
    PERFORM portal.fn_semantic_raise('GS403', 'institution_code_attestation_required');
  END IF;

  -- O22: Validate Patient Code and optional PublicIndividualID (never echo raw value on failure).
  v_name := omics_clinical.fn_validate_identifier_code(
    p_payload->>'name', 'patient_code', v_institution_id, p_user_id
  );
  v_public_individual_id := NULLIF(btrim(p_payload->>'public_individual_id'), '');
  IF v_public_individual_id IS NOT NULL THEN
    v_public_individual_id := omics_clinical.fn_validate_identifier_code(
      v_public_individual_id, 'public_individual_id', v_institution_id, p_user_id
    );
  END IF;

  INSERT INTO portal."Patients" (
    "InstitutionID", "Name", "Sex", "YearBorn", "Race", "Ethnicity", "ExternalID", "PublicIndividualID"
  )
  VALUES (
    v_institution_id,
    v_name,
    NULLIF(btrim(p_payload->>'sex'), ''),
    NULL,
    NULLIF(btrim(p_payload->>'race'), ''),
    NULLIF(btrim(p_payload->>'ethnicity'), ''),
    NULL,
    v_public_individual_id
  )
  RETURNING "ID" INTO v_id;

  IF omics_clinical.fn_meta_dual_write_enabled('patient') THEN
    PERFORM omics_clinical.sp_meta_mirror_patient(v_id);
  END IF;

  SELECT
    p."ID",
    p."Name"::text,
    p."InstitutionID",
    p."Sex"::text,
    NULL::integer,
    p."Race"::text,
    p."Ethnicity"::text,
    NULL::text,
    p."MetaObjectID",
    p."PublicIndividualID"::text
  INTO v_row
  FROM portal."Patients" p
  WHERE p."ID" = v_id;
  RETURN v_row;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_patient_update(
  p_user_id integer,
  p_payload jsonb
)
RETURNS portal.omics_patient_row
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_id integer;
  v_existing portal."Patients"%ROWTYPE;
  v_target_inst integer;
  v_name text;
  v_public_individual_id text;
  v_row portal.omics_patient_row;
BEGIN
  IF p_user_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS401', 'user required');
  END IF;

  -- Fail closed: SQL semantic update has no KEK/data key and must refuse plaintext restricted fields.
  IF (p_payload ? 'external_id')
     AND jsonb_typeof(p_payload -> 'external_id') <> 'null'
     AND NULLIF(btrim(p_payload ->> 'external_id'), '') IS NOT NULL THEN
    PERFORM portal.fn_semantic_raise(
      'GS400',
      'restricted_field_requires_g1_encryption: external_id cannot be written through SQL semantic update; use GoliathApp G1 encrypted Meta path (or public_individual_id for public archive ids)'
    );
  END IF;

  IF (p_payload ? 'year_born')
     AND jsonb_typeof(p_payload -> 'year_born') <> 'null'
     AND NULLIF(btrim(p_payload ->> 'year_born'), '') IS NOT NULL THEN
    PERFORM portal.fn_semantic_raise(
      'GS400',
      'restricted_field_requires_g1_encryption: year_born cannot be written through SQL semantic update; use GoliathApp G1 encrypted Meta path'
    );
  END IF;

  v_id := NULLIF(p_payload->>'patient_id', '')::integer;
  IF v_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS400', 'patient_id required');
  END IF;

  SELECT * INTO v_existing FROM portal."Patients" WHERE "ID" = v_id;
  IF NOT FOUND THEN
    PERFORM portal.fn_semantic_raise('GS404', 'patient not found');
  END IF;

  v_target_inst := COALESCE(NULLIF(p_payload->>'institution_id', '')::integer, v_existing."InstitutionID");

  -- O23: If assigning or moving to an institution, require an active attestation.
  IF v_target_inst IS NOT NULL
     AND (p_payload ? 'institution_id')
     AND NOT omics_clinical.fn_institution_has_active_code_attestation(v_target_inst) THEN
    PERFORM portal.fn_semantic_raise('GS403', 'institution_code_attestation_required');
  END IF;

  -- O22: Validate Patient Code when supplied.
  IF p_payload ? 'name' AND p_payload->>'name' IS NOT NULL THEN
    v_name := omics_clinical.fn_validate_identifier_code(
      p_payload->>'name', 'patient_code', v_target_inst, p_user_id
    );
  ELSE
    v_name := v_existing."Name";
  END IF;

  -- O22: Validate PublicIndividualID when supplied and non-empty.
  IF p_payload ? 'public_individual_id' THEN
    IF NULLIF(btrim(p_payload->>'public_individual_id'), '') IS NOT NULL THEN
      v_public_individual_id := omics_clinical.fn_validate_identifier_code(
        p_payload->>'public_individual_id', 'public_individual_id', v_target_inst, p_user_id
      );
    ELSE
      v_public_individual_id := NULL;
    END IF;
  ELSE
    v_public_individual_id := v_existing."PublicIndividualID";
  END IF;

  UPDATE portal."Patients" p
  SET
    "InstitutionID" = v_target_inst,
    "Name" = v_name,
    "Sex" = COALESCE(NULLIF(btrim(p_payload->>'sex'), ''), p."Sex"),
    "Race" = COALESCE(NULLIF(btrim(p_payload->>'race'), ''), p."Race"),
    "Ethnicity" = COALESCE(NULLIF(btrim(p_payload->>'ethnicity'), ''), p."Ethnicity"),
    "PublicIndividualID" = v_public_individual_id
  WHERE p."ID" = v_id;

  IF omics_clinical.fn_meta_dual_write_enabled('patient') THEN
    PERFORM omics_clinical.sp_meta_mirror_patient(v_id);
  END IF;

  SELECT
    p."ID",
    p."Name"::text,
    p."InstitutionID",
    p."Sex"::text,
    NULL::integer,
    p."Race"::text,
    p."Ethnicity"::text,
    NULL::text,
    p."MetaObjectID",
    p."PublicIndividualID"::text
  INTO v_row
  FROM portal."Patients" p
  WHERE p."ID" = v_id;
  RETURN v_row;
END;
$$;

REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_patient_list(integer, jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_patient_create(integer, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_patient_update(integer, jsonb) FROM PUBLIC;

DO $restricted_patient_grants$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'goliath_portal') THEN
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_patient_list(integer, jsonb, integer) TO goliath_portal;
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_patient_create(integer, jsonb) TO goliath_portal;
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_patient_update(integer, jsonb) TO goliath_portal;
  END IF;
END
$restricted_patient_grants$;

-- ---------------------------------------------------------------------------
-- 8. Upsert portal.semantic_attribute for public_individual_id on omics.patient
-- ---------------------------------------------------------------------------
DO $upsert_public_individual_id_attr$
DECLARE
  v_entity_id integer;
BEGIN
  IF to_regclass('portal.semantic_entity') IS NULL
     OR to_regprocedure('portal.sp_semantic_register_attribute(integer,text,text,text,text,text[],text)') IS NULL THEN
    RETURN;
  END IF;

  SELECT e.id INTO v_entity_id
  FROM portal.semantic_entity e
  WHERE e.namespace = 'omics' AND e.code = 'patient'
  LIMIT 1;

  IF v_entity_id IS NOT NULL THEN
    CALL portal.sp_semantic_register_attribute(
      v_entity_id,
      'public_individual_id',
      'public_individual_id',
      'string',
      'list',
      ARRAY['eq', 'ilike']::text[],
      'none'
    );
  END IF;
END
$upsert_public_individual_id_attr$;
