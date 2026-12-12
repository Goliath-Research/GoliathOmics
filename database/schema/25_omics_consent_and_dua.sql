-- 25_omics_consent_and_dua.sql
--
-- HIPAA Phase B: O12 — Consent and Data Use Agreement (DUA) tracking per study.
--
-- Adds Meta classes:
--   * omics/DataUseAgreement (methods: Create, Expire)
--   * omics/ConsentAttestation (methods: Record, Withdraw -> opens O19 erasure request)
--   * omics/Study.CheckAuthorization (refuses runs with missing/expired DUA or missing/withdrawn consent)
--
-- All fields are typed (enums, booleans, UTC timestamptz, SHA-256 hex, references); no raw JSON UX.
-- Partner holds actual consent documents in Options 1-2; Goliath stores attestations only.
-- Idempotent: safe to re-run after GoliathApp apply_schema.sh and files 01-24.

SET client_min_messages = warning;

CREATE SCHEMA IF NOT EXISTS omics_clinical;

-- ---------------------------------------------------------------------------
-- 1. Meta classes: omics/DataUseAgreement & omics/ConsentAttestation
-- ---------------------------------------------------------------------------
DO $register_o12_classes$
DECLARE
  v_parent_doc integer;
  v_parent_entity integer;
  v_dua_cls integer;
  v_consent_cls integer;
BEGIN
  SELECT c."ID" INTO v_parent_doc FROM "Meta"."Classes" c WHERE c."Name" = 'platform/Document' LIMIT 1;
  SELECT c."ID" INTO v_parent_entity FROM "Meta"."Classes" c WHERE c."Name" = 'platform/Entity' LIMIT 1;

  IF COALESCE(v_parent_doc, v_parent_entity) IS NOT NULL THEN
    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/DataUseAgreement', COALESCE(v_parent_doc, v_parent_entity), 'OmicsDataUseAgreement'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/DataUseAgreement');

    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/ConsentAttestation', COALESCE(v_parent_doc, v_parent_entity), 'OmicsConsentAttestation'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ConsentAttestation');
  END IF;

  SELECT c."ID" INTO v_dua_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/DataUseAgreement' LIMIT 1;
  IF v_dua_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_dua_cls, 'study_id', 'omics/ref/study', 'int',
      '{"type": "integer", "x-goliath-relation": {"class": "omics/Study", "key": "cfg_study_row_id"}}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_dua_cls, 'counterparty_institution_id', 'omics/ref/institution', 'int',
      '{"type": "integer", "x-goliath-relation": {"entity": "omics.institution", "class": "omics/Institution", "key": "institution_id"}}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_dua_cls, 'permitted_uses', 'omics/meta/dua_permitted_uses', 'array',
      '{"type": "array", "items": {"type": "string", "enum": ["research_methylation", "biomarker_validation", "qc_benchmarking", "assay_development"]}}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_dua_cls, 'reidentification_prohibited', 'omics/meta/bool', 'bool', '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_dua_cls, 'log_sharing_required', 'omics/meta/bool', 'bool', '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_dua_cls, 'starts_at_utc', 'omics/meta/datetime', 'datetime', '{"type": "string", "format": "date-time"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_dua_cls, 'expires_at_utc', 'omics/meta/datetime', 'datetime', '{"type": "string", "format": "date-time"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_dua_cls, 'document_sha256', 'omics/meta/sha256_hex', 'string', '{"type": "string", "pattern": "^[0-9a-f]{64}$"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_dua_cls, 'status', 'omics/meta/dua_status', 'string',
      '{"type": "string", "enum": ["active", "expired", "revoked"]}'::jsonb, true
    );
  END IF;

  SELECT c."ID" INTO v_consent_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ConsentAttestation' LIMIT 1;
  IF v_consent_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_consent_cls, 'study_id', 'omics/ref/study', 'int',
      '{"type": "integer", "x-goliath-relation": {"class": "omics/Study", "key": "cfg_study_row_id"}}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_consent_cls, 'subject_code', 'omics/meta/subject_code', 'string', '{"type": "string", "maxLength": 64}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_consent_cls, 'scope', 'omics/meta/consent_scope', 'array',
      '{"type": "array", "items": {"type": "string", "enum": ["methylation_analysis", "biomarker_research", "deidentified_results", "longitudinal_followup"]}}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_consent_cls, 'attested_at_utc', 'omics/meta/datetime', 'datetime', '{"type": "string", "format": "date-time"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_consent_cls, 'withdrawn_at_utc', 'omics/meta/datetime_nullable', 'datetime', '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_consent_cls, 'status', 'omics/meta/consent_status', 'string',
      '{"type": "string", "enum": ["active", "withdrawn"]}'::jsonb, true
    );
  END IF;

  PERFORM "Meta".sp_backfill_all_class_hierarchies();
END
$register_o12_classes$;

-- ---------------------------------------------------------------------------
-- 2. Backing tables (UTC timestamps only)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.data_use_agreement (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  study_id integer NOT NULL,
  counterparty_institution_id integer NOT NULL REFERENCES portal."Institutions" ("ID") ON DELETE RESTRICT,
  permitted_uses text[] NOT NULL
    CHECK (
      cardinality(permitted_uses) >= 1
      AND permitted_uses <@ ARRAY[
        'research_methylation', 'biomarker_validation', 'qc_benchmarking', 'assay_development'
      ]::text[]
    ),
  reidentification_prohibited boolean NOT NULL,
  log_sharing_required boolean NOT NULL DEFAULT false,
  starts_at_utc timestamptz NOT NULL,
  expires_at_utc timestamptz NOT NULL,
  document_sha256 text NOT NULL CHECK (document_sha256 ~ '^[0-9a-f]{64}$'),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'expired', 'revoked')),
  created_by_user_id integer NULL,
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  CHECK (expires_at_utc > starts_at_utc)
);

CREATE INDEX IF NOT EXISTS ix_omics_dua_study_status
  ON omics_clinical.data_use_agreement (study_id, status, expires_at_utc DESC);

CREATE TABLE IF NOT EXISTS omics_clinical.consent_attestation (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  study_id integer NOT NULL,
  subject_code text NOT NULL CHECK (length(btrim(subject_code)) BETWEEN 1 AND 64),
  scope text[] NOT NULL
    CHECK (
      cardinality(scope) >= 1
      AND scope <@ ARRAY[
        'methylation_analysis', 'biomarker_research', 'deidentified_results', 'longitudinal_followup'
      ]::text[]
    ),
  attested_at_utc timestamptz NOT NULL DEFAULT now(),
  withdrawn_at_utc timestamptz NULL,
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'withdrawn')),
  attested_by_user_id integer NULL,
  withdrawn_by_user_id integer NULL,
  created_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_omics_consent_study_subject
  ON omics_clinical.consent_attestation (study_id, subject_code, status);

-- Queue of O19 erasure requests opened when ConsentAttestation.Withdraw is called.
CREATE TABLE IF NOT EXISTS omics_clinical.erasure_request (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  study_id integer NOT NULL,
  subject_code text NOT NULL CHECK (length(btrim(subject_code)) BETWEEN 1 AND 64),
  consent_attestation_id integer NOT NULL REFERENCES omics_clinical.consent_attestation (id) ON DELETE CASCADE,
  requested_by_user_id integer NULL,
  requested_at_utc timestamptz NOT NULL DEFAULT now(),
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_progress', 'completed'))
);

-- ---------------------------------------------------------------------------
-- 3. Methods: DataUseAgreement.Create / Expire, ConsentAttestation.Record / Withdraw,
--    Study.CheckAuthorization / sp_study_assert_authorized
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.sp_dua_create(
  p_study_id integer,
  p_counterparty_institution_id integer,
  p_permitted_uses text[],
  p_reidentification_prohibited boolean,
  p_log_sharing_required boolean,
  p_starts_at_utc timestamptz,
  p_expires_at_utc timestamptz,
  p_document_sha256 text,
  p_actor_user_id integer DEFAULT NULL
)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_id integer;
BEGIN
  IF p_study_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS400', 'study_id required');
  END IF;
  IF NOT COALESCE(p_reidentification_prohibited, false) THEN
    PERFORM portal.fn_semantic_raise('GS400', 'dua_reidentification_prohibition_required');
  END IF;
  IF p_document_sha256 IS NULL OR lower(p_document_sha256) !~ '^[0-9a-f]{64}$' THEN
    PERFORM portal.fn_semantic_raise('GS400', 'dua_document_sha256_invalid');
  END IF;
  IF p_starts_at_utc IS NULL OR p_expires_at_utc IS NULL OR p_expires_at_utc <= p_starts_at_utc THEN
    PERFORM portal.fn_semantic_raise('GS400', 'dua_validity_window_invalid');
  END IF;

  INSERT INTO omics_clinical.data_use_agreement (
    study_id,
    counterparty_institution_id,
    permitted_uses,
    reidentification_prohibited,
    log_sharing_required,
    starts_at_utc,
    expires_at_utc,
    document_sha256,
    status,
    created_by_user_id
  ) VALUES (
    p_study_id,
    p_counterparty_institution_id,
    p_permitted_uses,
    true,
    COALESCE(p_log_sharing_required, false),
    p_starts_at_utc,
    p_expires_at_utc,
    lower(p_document_sha256),
    CASE WHEN p_expires_at_utc <= now() THEN 'expired' ELSE 'active' END,
    p_actor_user_id
  )
  RETURNING id INTO v_id;

  RETURN v_id;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_dua_expire_due()
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_count integer;
BEGIN
  UPDATE omics_clinical.data_use_agreement
  SET status = 'expired'
  WHERE status = 'active'
    AND expires_at_utc <= now();
  GET DIAGNOSTICS v_count = ROW_COUNT;
  RETURN v_count;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_consent_attestation_record(
  p_study_id integer,
  p_subject_code text,
  p_scope text[],
  p_attested_by_user_id integer DEFAULT NULL,
  p_attested_at_utc timestamptz DEFAULT now()
)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_code text;
  v_id integer;
BEGIN
  IF p_study_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS400', 'study_id required');
  END IF;
  -- Validate subject code via O22 validator (no raw PHI accepted).
  v_code := omics_clinical.fn_validate_identifier_code(
    p_subject_code, 'patient_code', NULL, p_attested_by_user_id
  );

  INSERT INTO omics_clinical.consent_attestation (
    study_id,
    subject_code,
    scope,
    attested_at_utc,
    status,
    attested_by_user_id
  ) VALUES (
    p_study_id,
    v_code,
    p_scope,
    COALESCE(p_attested_at_utc, now()),
    'active',
    p_attested_by_user_id
  )
  RETURNING id INTO v_id;

  RETURN v_id;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_consent_attestation_withdraw(
  p_attestation_id integer,
  p_actor_user_id integer DEFAULT NULL
)
RETURNS bigint
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_study_id integer;
  v_subject_code text;
  v_erasure_id bigint;
BEGIN
  UPDATE omics_clinical.consent_attestation
  SET status = 'withdrawn',
      withdrawn_at_utc = now(),
      withdrawn_by_user_id = p_actor_user_id
  WHERE id = p_attestation_id
    AND status <> 'withdrawn'
  RETURNING study_id, subject_code INTO v_study_id, v_subject_code;

  IF v_study_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS404', 'consent_attestation_not_found');
  END IF;

  INSERT INTO omics_clinical.erasure_request (
    study_id, subject_code, consent_attestation_id, requested_by_user_id, status
  ) VALUES (
    v_study_id, v_subject_code, p_attestation_id, p_actor_user_id, 'open'
  )
  RETURNING id INTO v_erasure_id;

  RETURN v_erasure_id;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_study_check_authorization(
  p_study_id integer,
  p_subject_codes text[] DEFAULT NULL,
  p_required_use text DEFAULT NULL
)
RETURNS jsonb
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_has_any_dua boolean;
  v_has_active_dua boolean;
  v_has_use_dua boolean;
  v_code text;
  v_has_withdrawn boolean;
  v_has_active_consent boolean;
BEGIN
  IF p_study_id IS NULL THEN
    RETURN jsonb_build_object('authorized', false, 'reason_code', 'study_id_missing');
  END IF;

  SELECT EXISTS (
    SELECT 1 FROM omics_clinical.data_use_agreement d WHERE d.study_id = p_study_id
  ) INTO v_has_any_dua;

  IF NOT v_has_any_dua THEN
    RETURN jsonb_build_object('authorized', false, 'reason_code', 'dua_missing');
  END IF;

  SELECT EXISTS (
    SELECT 1
    FROM omics_clinical.data_use_agreement d
    WHERE d.study_id = p_study_id
      AND d.status = 'active'
      AND d.reidentification_prohibited = true
      AND d.starts_at_utc <= now()
      AND d.expires_at_utc > now()
  ) INTO v_has_active_dua;

  IF NOT v_has_active_dua THEN
    RETURN jsonb_build_object('authorized', false, 'reason_code', 'dua_expired');
  END IF;

  IF p_required_use IS NOT NULL AND btrim(p_required_use) <> '' THEN
    SELECT EXISTS (
      SELECT 1
      FROM omics_clinical.data_use_agreement d
      WHERE d.study_id = p_study_id
        AND d.status = 'active'
        AND d.reidentification_prohibited = true
        AND d.starts_at_utc <= now()
        AND d.expires_at_utc > now()
        AND p_required_use = ANY(d.permitted_uses)
    ) INTO v_has_use_dua;

    IF NOT v_has_use_dua THEN
      RETURN jsonb_build_object('authorized', false, 'reason_code', 'dua_use_not_permitted');
    END IF;
  END IF;

  IF p_subject_codes IS NOT NULL AND cardinality(p_subject_codes) > 0 THEN
    FOREACH v_code IN ARRAY p_subject_codes LOOP
      SELECT EXISTS (
        SELECT 1
        FROM omics_clinical.consent_attestation c
        WHERE c.study_id = p_study_id
          AND c.subject_code = v_code
          AND (c.status = 'withdrawn' OR c.withdrawn_at_utc IS NOT NULL)
      ) INTO v_has_withdrawn;

      IF v_has_withdrawn THEN
        RETURN jsonb_build_object('authorized', false, 'reason_code', 'consent_withdrawn');
      END IF;

      SELECT EXISTS (
        SELECT 1
        FROM omics_clinical.consent_attestation c
        WHERE c.study_id = p_study_id
          AND c.subject_code = v_code
          AND c.status = 'active'
          AND c.withdrawn_at_utc IS NULL
      ) INTO v_has_active_consent;

      IF NOT v_has_active_consent THEN
        RETURN jsonb_build_object('authorized', false, 'reason_code', 'consent_missing');
      END IF;
    END LOOP;
  END IF;

  RETURN jsonb_build_object('authorized', true, 'reason_code', 'ok');
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_study_assert_authorized(
  p_study_id integer,
  p_subject_codes text[] DEFAULT NULL,
  p_required_use text DEFAULT NULL
)
RETURNS void
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_res jsonb;
BEGIN
  v_res := omics_clinical.fn_study_check_authorization(p_study_id, p_subject_codes, p_required_use);
  IF NOT COALESCE((v_res->>'authorized')::boolean, false) THEN
    PERFORM portal.fn_semantic_raise(
      'GS403',
      format('study_authorization_refused:%s', COALESCE(v_res->>'reason_code', 'unauthorized'))
    );
  END IF;
END;
$$;

-- Register Meta methods on omics/DataUseAgreement, omics/ConsentAttestation, and omics/Study.
DO $register_o12_methods$
DECLARE
  v_dua_cls integer;
  v_consent_cls integer;
  v_study_cls integer;
BEGIN
  SELECT c."ID" INTO v_dua_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/DataUseAgreement' LIMIT 1;
  IF v_dua_cls IS NOT NULL THEN
    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    VALUES
      (
        v_dua_cls,
        'Create',
        'Register an active Data Use Agreement for a study (O12).',
        'sql',
        'omics_clinical.sp_dua_create',
        false
      ),
      (
        v_dua_cls,
        'Expire',
        'Mark active DUAs past expires_at_utc as expired (scheduled O12 job).',
        'sql',
        'omics_clinical.sp_dua_expire_due',
        false
      )
    ON CONFLICT ("ClassID", "Name") DO UPDATE SET
      "Description" = EXCLUDED."Description",
      "ImplKind" = EXCLUDED."ImplKind",
      "ImplRef" = EXCLUDED."ImplRef",
      "IsAbstract" = EXCLUDED."IsAbstract";
  END IF;

  SELECT c."ID" INTO v_consent_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ConsentAttestation' LIMIT 1;
  IF v_consent_cls IS NOT NULL THEN
    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    VALUES
      (
        v_consent_cls,
        'Record',
        'Record a partner consent attestation for a coded subject in a study (O12).',
        'sql',
        'omics_clinical.sp_consent_attestation_record',
        false
      ),
      (
        v_consent_cls,
        'Withdraw',
        'Withdraw a consent attestation and open an O19 erasure request.',
        'sql',
        'omics_clinical.sp_consent_attestation_withdraw',
        false
      )
    ON CONFLICT ("ClassID", "Name") DO UPDATE SET
      "Description" = EXCLUDED."Description",
      "ImplKind" = EXCLUDED."ImplKind",
      "ImplRef" = EXCLUDED."ImplRef",
      "IsAbstract" = EXCLUDED."IsAbstract";
  END IF;

  SELECT c."ID" INTO v_study_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/Study' LIMIT 1;
  IF v_study_cls IS NOT NULL THEN
    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    VALUES (
      v_study_cls,
      'CheckAuthorization',
      'Verify active DUA and active consent attestations for a study before workflow start (O12).',
      'sql',
      'omics_clinical.fn_study_check_authorization',
      false
    )
    ON CONFLICT ("ClassID", "Name") DO UPDATE SET
      "Description" = EXCLUDED."Description",
      "ImplKind" = EXCLUDED."ImplKind",
      "ImplRef" = EXCLUDED."ImplRef",
      "IsAbstract" = EXCLUDED."IsAbstract";
  END IF;
END
$register_o12_methods$;
