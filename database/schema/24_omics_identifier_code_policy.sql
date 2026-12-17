-- 24_omics_identifier_code_policy.sql
--
-- HIPAA Phase B:
--   * O22: Validation of Patient Code (Patients.Name) and ExternalID, Meta class
--          omics/IdentifierCodePolicy (method Validate), typed fields on omics/Institution,
--          rejection log (rule hit ONLY, never the rejected raw value), and non-destructive
--          audit of existing rows.
--   * O23: Meta class omics/InstitutionCodeAttestation (methods Attest, Withdraw, ExpireDue)
--          requiring an active partner attestation that codes are random (45 CFR 164.514(c))
--          before patient creation or sample intake for that institution.
--
-- Timestamps: all UTC timestamptz (*_at_utc).
-- Idempotent: safe to re-run after GoliathApp apply_schema.sh and files 01-23.

SET client_min_messages = warning;

CREATE SCHEMA IF NOT EXISTS omics_clinical;

-- ---------------------------------------------------------------------------
-- 1. Meta classes: omics/IdentifierCodePolicy & omics/InstitutionCodeAttestation
-- ---------------------------------------------------------------------------
DO $register_o22_o23_classes$
DECLARE
  v_parent_entity integer;
  v_parent_doc integer;
  v_policy_cls integer;
  v_att_cls integer;
  v_inst_cls integer;
BEGIN
  SELECT c."ID" INTO v_parent_entity FROM "Meta"."Classes" c WHERE c."Name" = 'platform/Entity' LIMIT 1;
  SELECT c."ID" INTO v_parent_doc FROM "Meta"."Classes" c WHERE c."Name" = 'platform/Document' LIMIT 1;

  IF v_parent_entity IS NOT NULL THEN
    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/IdentifierCodePolicy', v_parent_entity, 'OmicsIdentifierCodePolicy'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/IdentifierCodePolicy');
  END IF;

  IF COALESCE(v_parent_doc, v_parent_entity) IS NOT NULL THEN
    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/InstitutionCodeAttestation', COALESCE(v_parent_doc, v_parent_entity), 'OmicsInstitutionCodeAttestation'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/InstitutionCodeAttestation');
  END IF;

  -- Typed fields on omics/Institution (O22): pattern kind enum + length range + ExternalIdPurpose enum.
  SELECT c."ID" INTO v_inst_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/Institution' LIMIT 1;
  IF v_inst_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_inst_cls, 'patient_code_pattern', 'omics/meta/patient_code_pattern', 'string',
      '{"type": ["string", "null"], "enum": ["prefix_base32", "prefix_alnum", "public_archive_accession", "institution_alnum", null]}'::jsonb,
      false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_inst_cls, 'patient_code_min_length', 'omics/meta/int_nullable', 'int',
      '{"type": ["integer", "null"]}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_inst_cls, 'patient_code_max_length', 'omics/meta/int_nullable', 'int',
      '{"type": ["integer", "null"]}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_inst_cls, 'external_id_purpose', 'omics/meta/external_id_purpose', 'string',
      '{"type": ["string", "null"], "enum": ["public_archive_accession", "secondary_partner_code", "not_used", null]}'::jsonb,
      false
    );
  END IF;

  -- Typed fields on omics/InstitutionCodeAttestation (O23).
  SELECT c."ID" INTO v_att_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/InstitutionCodeAttestation' LIMIT 1;
  IF v_att_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_att_cls, 'institution_id', 'omics/ref/institution', 'int',
      '{"type": "integer", "x-goliath-relation": {"entity": "omics.institution", "class": "omics/Institution", "key": "institution_id"}}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_att_cls, 'attested_by_user_id', 'omics/meta/int', 'int', '{"type": "integer"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_att_cls, 'statement_version', 'omics/meta/statement_version', 'string', '{"type": "string", "maxLength": 32}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_att_cls, 'codes_randomly_assigned', 'omics/meta/bool', 'bool', '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_att_cls, 'not_derived_from_identifiers', 'omics/meta/bool', 'bool', '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_att_cls, 'mechanism_not_disclosed', 'omics/meta/bool', 'bool', '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_att_cls, 'attested_at_utc', 'omics/meta/datetime', 'datetime', '{"type": "string", "format": "date-time"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_att_cls, 'review_due_at_utc', 'omics/meta/datetime', 'datetime', '{"type": "string", "format": "date-time"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_att_cls, 'signed_document_sha256', 'omics/meta/sha256_hex', 'string', '{"type": "string", "pattern": "^[0-9a-f]{64}$"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_att_cls, 'status', 'omics/meta/attestation_status', 'string',
      '{"type": "string", "enum": ["active", "withdrawn", "expired"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_att_cls, 'withdrawn_at_utc', 'omics/meta/datetime_nullable', 'datetime', '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false
    );
  END IF;

  PERFORM "Meta".sp_backfill_all_class_hierarchies();
END
$register_o22_o23_classes$;

-- ---------------------------------------------------------------------------
-- 2. Backing tables (UTC timestamps only; rejection log NEVER stores raw value)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.institution_code_policy (
  institution_id integer PRIMARY KEY REFERENCES portal."Institutions" ("ID") ON DELETE CASCADE,
  patient_code_pattern text NULL
    CHECK (patient_code_pattern IS NULL OR patient_code_pattern IN (
      'prefix_base32', 'prefix_alnum', 'public_archive_accession', 'institution_alnum'
    )),
  patient_code_min_length integer NULL CHECK (patient_code_min_length IS NULL OR (patient_code_min_length BETWEEN 4 AND 64)),
  patient_code_max_length integer NULL CHECK (patient_code_max_length IS NULL OR (patient_code_max_length BETWEEN 4 AND 64)),
  external_id_purpose text NOT NULL DEFAULT 'secondary_partner_code'
    CHECK (external_id_purpose IN ('public_archive_accession', 'secondary_partner_code', 'not_used')),
  updated_at_utc timestamptz NOT NULL DEFAULT now(),
  CHECK (
    patient_code_min_length IS NULL
    OR patient_code_max_length IS NULL
    OR patient_code_min_length <= patient_code_max_length
  )
);

CREATE TABLE IF NOT EXISTS omics_clinical.identifier_code_rejection_log (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  recorded_at_utc timestamptz NOT NULL DEFAULT now(),
  institution_id integer NULL,
  entity_kind text NOT NULL CHECK (entity_kind IN ('patient_code', 'external_id', 'sample_code')),
  rule_hit text NOT NULL CHECK (rule_hit IN (
    'reject_empty',
    'reject_invalid_chars',
    'reject_personal_name',
    'reject_ssn',
    'reject_phone',
    'reject_email',
    'reject_date',
    'reject_mrn_digit_run',
    'reject_pattern_mismatch',
    'reject_external_id_not_used'
  )),
  actor_user_id integer NULL
);

CREATE TABLE IF NOT EXISTS omics_clinical.institution_code_attestation (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  institution_id integer NOT NULL REFERENCES portal."Institutions" ("ID") ON DELETE CASCADE,
  attested_by_user_id integer NOT NULL,
  statement_version text NOT NULL CHECK (length(btrim(statement_version)) BETWEEN 1 AND 32),
  codes_randomly_assigned boolean NOT NULL,
  not_derived_from_identifiers boolean NOT NULL,
  mechanism_not_disclosed boolean NOT NULL,
  attested_at_utc timestamptz NOT NULL DEFAULT now(),
  review_due_at_utc timestamptz NOT NULL,
  signed_document_sha256 text NOT NULL CHECK (signed_document_sha256 ~ '^[0-9a-f]{64}$'),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'withdrawn', 'expired')),
  withdrawn_at_utc timestamptz NULL,
  withdrawn_by_user_id integer NULL,
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  CHECK (review_due_at_utc > attested_at_utc)
);

CREATE INDEX IF NOT EXISTS ix_omics_inst_code_att_inst_status
  ON omics_clinical.institution_code_attestation (institution_id, status, review_due_at_utc DESC);

CREATE TABLE IF NOT EXISTS omics_clinical.code_attestation_review (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  attestation_id integer NOT NULL REFERENCES omics_clinical.institution_code_attestation (id) ON DELETE CASCADE,
  institution_id integer NOT NULL REFERENCES portal."Institutions" ("ID") ON DELETE CASCADE,
  opened_by_user_id integer NULL,
  opened_at_utc timestamptz NOT NULL DEFAULT now(),
  reason_code text NOT NULL DEFAULT 'attestation_withdrawn' CHECK (length(btrim(reason_code)) BETWEEN 1 AND 64),
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_review', 'resolved'))
);

-- ---------------------------------------------------------------------------
-- 3. O22 Validator functions (pure check + enforcing Validate method + audit)
-- ---------------------------------------------------------------------------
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

CREATE OR REPLACE FUNCTION omics_clinical.fn_validate_identifier_code(
  p_value text,
  p_entity_kind text DEFAULT 'patient_code',
  p_institution_id integer DEFAULT NULL,
  p_actor_user_id integer DEFAULT NULL
)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_rule text;
BEGIN
  v_rule := omics_clinical.fn_check_identifier_code(p_value, p_entity_kind, p_institution_id);
  IF v_rule IS NOT NULL THEN
    -- Record ONLY the rule hit, NEVER the rejected raw value.
    INSERT INTO omics_clinical.identifier_code_rejection_log (
      institution_id, entity_kind, rule_hit, actor_user_id
    ) VALUES (
      p_institution_id, p_entity_kind, v_rule, p_actor_user_id
    );
    PERFORM portal.fn_semantic_raise('GS400', format('identifier_code_rejected:%s', v_rule));
  END IF;
  RETURN btrim(p_value);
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
  SELECT p."ID" AS patient_id, 'external_id'::text AS field_name,
         omics_clinical.fn_check_identifier_code(p."ExternalID", 'external_id', p."InstitutionID") AS rule_hit
  FROM portal."Patients" p
  WHERE p."ExternalID" IS NOT NULL
    AND btrim(p."ExternalID") <> ''
    AND omics_clinical.fn_check_identifier_code(p."ExternalID", 'external_id', p."InstitutionID") IS NOT NULL
  ORDER BY 1, 2;
$$;

-- ---------------------------------------------------------------------------
-- 4. O23 InstitutionCodeAttestation methods (Attest, Withdraw, ExpireDue)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.fn_institution_has_active_code_attestation(
  p_institution_id integer
)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
  SELECT EXISTS (
    SELECT 1
    FROM omics_clinical.institution_code_attestation a
    WHERE a.institution_id = p_institution_id
      AND a.status = 'active'
      AND a.codes_randomly_assigned = true
      AND a.not_derived_from_identifiers = true
      AND a.mechanism_not_disclosed = true
      AND a.review_due_at_utc > now()
  );
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_institution_code_attest(
  p_institution_id integer,
  p_attested_by_user_id integer,
  p_statement_version text,
  p_codes_randomly_assigned boolean,
  p_not_derived_from_identifiers boolean,
  p_mechanism_not_disclosed boolean,
  p_review_due_at_utc timestamptz,
  p_signed_document_sha256 text
)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_id integer;
BEGIN
  IF p_institution_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS400', 'institution_id required');
  END IF;
  IF p_attested_by_user_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS401', 'attested_by_user_id required');
  END IF;
  IF NOT (COALESCE(p_codes_randomly_assigned, false)
          AND COALESCE(p_not_derived_from_identifiers, false)
          AND COALESCE(p_mechanism_not_disclosed, false)) THEN
    PERFORM portal.fn_semantic_raise('GS400', 'all_code_randomness_attestations_required');
  END IF;
  IF p_signed_document_sha256 IS NULL OR p_signed_document_sha256 !~ '^[0-9a-f]{64}$' THEN
    PERFORM portal.fn_semantic_raise('GS400', 'signed_document_sha256_invalid');
  END IF;
  IF p_review_due_at_utc IS NULL OR p_review_due_at_utc <= now() THEN
    PERFORM portal.fn_semantic_raise('GS400', 'review_due_at_utc_must_be_future');
  END IF;

  INSERT INTO omics_clinical.institution_code_attestation (
    institution_id,
    attested_by_user_id,
    statement_version,
    codes_randomly_assigned,
    not_derived_from_identifiers,
    mechanism_not_disclosed,
    attested_at_utc,
    review_due_at_utc,
    signed_document_sha256,
    status
  ) VALUES (
    p_institution_id,
    p_attested_by_user_id,
    btrim(p_statement_version),
    true,
    true,
    true,
    now(),
    p_review_due_at_utc,
    lower(p_signed_document_sha256),
    'active'
  )
  RETURNING id INTO v_id;

  RETURN v_id;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_institution_code_attestation_withdraw(
  p_attestation_id integer,
  p_actor_user_id integer,
  p_reason_code text DEFAULT 'attestation_withdrawn'
)
RETURNS bigint
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_inst_id integer;
  v_review_id bigint;
BEGIN
  UPDATE omics_clinical.institution_code_attestation
  SET status = 'withdrawn',
      withdrawn_at_utc = now(),
      withdrawn_by_user_id = p_actor_user_id
  WHERE id = p_attestation_id
    AND status <> 'withdrawn'
  RETURNING institution_id INTO v_inst_id;

  IF v_inst_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS404', 'institution_code_attestation_not_found');
  END IF;

  INSERT INTO omics_clinical.code_attestation_review (
    attestation_id, institution_id, opened_by_user_id, reason_code, status
  ) VALUES (
    p_attestation_id, v_inst_id, p_actor_user_id, COALESCE(NULLIF(btrim(p_reason_code), ''), 'attestation_withdrawn'), 'open'
  )
  RETURNING id INTO v_review_id;

  RETURN v_review_id;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_institution_code_attestation_expire_due()
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_count integer;
BEGIN
  UPDATE omics_clinical.institution_code_attestation
  SET status = 'expired'
  WHERE status = 'active'
    AND review_due_at_utc <= now();
  GET DIAGNOSTICS v_count = ROW_COUNT;
  RETURN v_count;
END;
$$;

-- Register Meta methods on omics/IdentifierCodePolicy and omics/InstitutionCodeAttestation.
DO $register_o22_o23_methods$
DECLARE
  v_policy_cls integer;
  v_att_cls integer;
BEGIN
  SELECT c."ID" INTO v_policy_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/IdentifierCodePolicy' LIMIT 1;
  IF v_policy_cls IS NOT NULL THEN
    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    VALUES (
      v_policy_cls,
      'Validate',
      'Validate Patient Code or ExternalID against HIPAA O22 identifier rules (records rule hit only).',
      'sql',
      'omics_clinical.fn_validate_identifier_code',
      false
    )
    ON CONFLICT ("ClassID", "Name") DO UPDATE SET
      "Description" = EXCLUDED."Description",
      "ImplKind" = EXCLUDED."ImplKind",
      "ImplRef" = EXCLUDED."ImplRef",
      "IsAbstract" = EXCLUDED."IsAbstract";
  END IF;

  SELECT c."ID" INTO v_att_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/InstitutionCodeAttestation' LIMIT 1;
  IF v_att_cls IS NOT NULL THEN
    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    VALUES
      (
        v_att_cls,
        'Attest',
        'Record an active institution code randomness attestation (45 CFR 164.514(c), O23).',
        'sql',
        'omics_clinical.sp_institution_code_attest',
        false
      ),
      (
        v_att_cls,
        'Withdraw',
        'Withdraw an institution code attestation, blocking new intake and opening a review.',
        'sql',
        'omics_clinical.sp_institution_code_attestation_withdraw',
        false
      ),
      (
        v_att_cls,
        'ExpireDue',
        'Mark active attestations whose review_due_at_utc has passed as expired.',
        'sql',
        'omics_clinical.sp_institution_code_attestation_expire_due',
        false
      )
    ON CONFLICT ("ClassID", "Name") DO UPDATE SET
      "Description" = EXCLUDED."Description",
      "ImplKind" = EXCLUDED."ImplKind",
      "ImplRef" = EXCLUDED."ImplRef",
      "IsAbstract" = EXCLUDED."IsAbstract";
  END IF;
END
$register_o22_o23_methods$;

-- ---------------------------------------------------------------------------
-- 5. Wire O22 + O23 into Patient write paths & Meta mirror (Label = validated code)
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
  v_payload := jsonb_build_object(
    'Label', v_validated_code,
    'legacy_patient_id', v_row."ID",
    'institution_id', v_row."InstitutionID",
    'name', v_validated_code,
    'sex', v_row."Sex",
    'year_born', v_row."YearBorn",
    'race', v_row."Race",
    'ethnicity', v_row."Ethnicity",
    'external_id', v_row."ExternalID"
  );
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
  v_external_id text;
  v_id integer;
  v_row portal.omics_patient_row;
BEGIN
  IF p_user_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS401', 'user required');
  END IF;

  v_institution_id := NULLIF(p_payload->>'institution_id', '')::integer;

  -- O23: Institution must have an active code randomness attestation before patient creation.
  IF v_institution_id IS NOT NULL
     AND NOT omics_clinical.fn_institution_has_active_code_attestation(v_institution_id) THEN
    PERFORM portal.fn_semantic_raise('GS403', 'institution_code_attestation_required');
  END IF;

  -- O22: Validate Patient Code and optional ExternalID (never echo raw value on failure).
  v_name := omics_clinical.fn_validate_identifier_code(
    p_payload->>'name', 'patient_code', v_institution_id, p_user_id
  );
  v_external_id := NULLIF(btrim(p_payload->>'external_id'), '');
  IF v_external_id IS NOT NULL THEN
    v_external_id := omics_clinical.fn_validate_identifier_code(
      v_external_id, 'external_id', v_institution_id, p_user_id
    );
  END IF;

  INSERT INTO portal."Patients" (
    "InstitutionID", "Name", "Sex", "YearBorn", "Race", "Ethnicity", "ExternalID"
  )
  VALUES (
    v_institution_id,
    v_name,
    NULLIF(btrim(p_payload->>'sex'), ''),
    NULLIF(p_payload->>'year_born', '')::integer,
    NULLIF(btrim(p_payload->>'race'), ''),
    NULLIF(btrim(p_payload->>'ethnicity'), ''),
    v_external_id
  )
  RETURNING "ID" INTO v_id;

  IF omics_clinical.fn_meta_dual_write_enabled('patient') THEN
    PERFORM omics_clinical.sp_meta_mirror_patient(v_id);
  END IF;

  SELECT
    v.patient_id, v.name, v.institution_id, v.sex, v.year_born, v.race, v.ethnicity, v.external_id
  INTO v_row
  FROM omics_clinical.v_patient v
  WHERE v.patient_id = v_id;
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
  v_external_id text;
  v_row portal.omics_patient_row;
BEGIN
  IF p_user_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS401', 'user required');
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

  -- O22: Validate ExternalID when supplied and non-empty.
  IF p_payload ? 'external_id' AND NULLIF(btrim(p_payload->>'external_id'), '') IS NOT NULL THEN
    v_external_id := omics_clinical.fn_validate_identifier_code(
      p_payload->>'external_id', 'external_id', v_target_inst, p_user_id
    );
  ELSE
    v_external_id := v_existing."ExternalID";
  END IF;

  UPDATE portal."Patients" p
  SET
    "InstitutionID" = v_target_inst,
    "Name" = v_name,
    "Sex" = COALESCE(NULLIF(btrim(p_payload->>'sex'), ''), p."Sex"),
    "YearBorn" = COALESCE(NULLIF(p_payload->>'year_born', '')::integer, p."YearBorn"),
    "Race" = COALESCE(NULLIF(btrim(p_payload->>'race'), ''), p."Race"),
    "Ethnicity" = COALESCE(NULLIF(btrim(p_payload->>'ethnicity'), ''), p."Ethnicity"),
    "ExternalID" = v_external_id
  WHERE p."ID" = v_id;

  IF omics_clinical.fn_meta_dual_write_enabled('patient') THEN
    PERFORM omics_clinical.sp_meta_mirror_patient(v_id);
  END IF;

  SELECT
    v.patient_id, v.name, v.institution_id, v.sex, v.year_born, v.race, v.ethnicity, v.external_id
  INTO v_row
  FROM omics_clinical.v_patient v
  WHERE v.patient_id = v_id;
  RETURN v_row;
END;
$$;
