-- 34_omics_semantic_ui_phase4.sql
--
-- GoliathOmics Semantic UI Phase 4: Child-App Adoption of GoliathApp Phases 1-3.
--
-- Adds:
--   1. Join reference fields on omics/Study (customer_id) and omics/SequencingRun (lab_batch_id),
--      plus HIPAA sensitivity classification on omics/SequencingRun and omics/AlignmentResult.
--   2. Semantic list & action functions:
--        omics_clinical.fn_semantic_lab_batch_list
--        omics_clinical.fn_semantic_study_list
--        omics_clinical.fn_semantic_study_request_start (typed wrapper over portal.sp_request_study_start)
--        omics_clinical.fn_semantic_sequencing_run_list
--        omics_clinical.fn_semantic_alignment_result_list
--   3. Typed workflow action study.request_start + omics/Study.request_study_start Meta.Methods
--      binding (zero raw JSON parameters) + portal.semantic_action_binding.
--   4. Meta.MetaLinks across Customer -> Study -> Patient/Sample -> LabBatch ->
--      SequencingRun -> AlignmentResult (synced into portal.semantic_relation).
--   5. Entity-bound platform/EntityDashboardTemplate objects for omics.study,
--      omics.lab_batch, omics.sequencing_run, and omics.alignment_result with SSE refresh.
--
-- Metadata-only, idempotent, UTC timestamps, preserves all HIPAA Phases A-G controls.

SET client_min_messages = warning;

CREATE SCHEMA IF NOT EXISTS omics_clinical;

-- ---------------------------------------------------------------------------
-- 1. Reference fields on omics/Study and omics/SequencingRun + sensitivity
-- ---------------------------------------------------------------------------
SELECT omics_clinical.fn_meta_ensure_wf_type(
  'omics/ref/customer', 'int',
  '{"type": ["integer", "null"], "x-goliath-relation": {"entity": "omics.customer", "class": "omics/Customer", "key": "legacy_customer_id"}}'::jsonb
);
SELECT omics_clinical.fn_meta_ensure_wf_type(
  'omics/ref/lab_batch', 'int',
  '{"type": ["integer", "null"], "x-goliath-relation": {"entity": "omics.lab_batch", "class": "omics/LabBatch", "key": "legacy_batch_id"}}'::jsonb
);

DO $phase4_fields$
DECLARE
  v_study integer;
  v_run integer;
  v_aln integer;
  v_has_sensitivity boolean;
BEGIN
  SELECT c."ID" INTO v_study FROM "Meta"."Classes" c WHERE c."Name" = 'omics/Study';
  IF v_study IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_study,
      'customer_id',
      'omics/ref/customer',
      'int',
      '{"type": ["integer", "null"], "x-goliath-relation": {"entity": "omics.customer", "class": "omics/Customer", "key": "legacy_customer_id"}}'::jsonb,
      false
    );
    PERFORM "Meta".sp_class_regenerate_views(v_study);
  END IF;

  SELECT c."ID" INTO v_run FROM "Meta"."Classes" c WHERE c."Name" = 'omics/SequencingRun';
  IF v_run IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_run,
      'lab_batch_id',
      'omics/ref/lab_batch',
      'int',
      '{"type": ["integer", "null"], "x-goliath-relation": {"entity": "omics.lab_batch", "class": "omics/LabBatch", "key": "legacy_batch_id"}}'::jsonb,
      false
    );
    PERFORM "Meta".sp_class_regenerate_views(v_run);
  END IF;

  SELECT c."ID" INTO v_aln FROM "Meta"."Classes" c WHERE c."Name" = 'omics/AlignmentResult';

  SELECT EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = 'Meta'
      AND table_name = 'Fields'
      AND column_name = 'Sensitivity'
  ) INTO v_has_sensitivity;

  IF v_has_sensitivity THEN
    IF v_run IS NOT NULL THEN
      UPDATE "Meta"."Fields" f
      SET "Sensitivity" = 'sensitive'
      WHERE f."ClassID" = v_run
        AND f."Name" = 'sample_name'
        AND COALESCE(f."Sensitivity", 'none') NOT IN ('sensitive', 'restricted');
    END IF;
    IF v_aln IS NOT NULL THEN
      UPDATE "Meta"."Fields" f
      SET "Sensitivity" = 'sensitive'
      WHERE f."ClassID" = v_aln
        AND f."Name" = 'sample_name'
        AND COALESCE(f."Sensitivity", 'none') NOT IN ('sensitive', 'restricted');

      UPDATE "Meta"."Fields" f
      SET "Sensitivity" = 'internal'
      WHERE f."ClassID" = v_aln
        AND f."Name" IN ('bam_path', 'output_dir', 'qc_metrics_path')
        AND COALESCE(f."Sensitivity", 'none') = 'none';
    END IF;
  END IF;
END
$phase4_fields$;

-- ---------------------------------------------------------------------------
-- 2. Meta object ID resolvers & semantic list functions
--    Relation attributes/filters in semantic list requests always carry and
--    filter by the target record's Meta object ID ("Meta"."Objs"."ID"),
--    returning NULL when a legacy/internal reference has no Meta object.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.fn_resolve_study_meta_id(p_raw_id bigint)
RETURNS integer
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, "Meta", cfg, pg_temp
AS $$
DECLARE
  v_meta_id integer;
BEGIN
  IF p_raw_id IS NULL THEN
    RETURN NULL;
  END IF;

  IF to_regclass('omics_clinical.study_meta_link') IS NOT NULL THEN
    SELECT l.meta_obj_id INTO v_meta_id
    FROM omics_clinical.study_meta_link l
    WHERE l.study_row_id = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;
  END IF;

  IF to_regclass('"Meta"."VOmicsStudy"') IS NOT NULL THEN
    SELECT vs."ID"::integer INTO v_meta_id
    FROM "Meta"."VOmicsStudy" vs
    WHERE NULLIF(btrim(COALESCE(vs.cfg_study_row_id::text, '')), '')::bigint = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;

    IF p_raw_id BETWEEN 1 AND 2147483647 AND (
      to_regclass('cfg.study') IS NULL
      OR NOT EXISTS (SELECT 1 FROM cfg.study cs WHERE cs.id = p_raw_id)
    ) THEN
      SELECT vs."ID"::integer INTO v_meta_id
      FROM "Meta"."VOmicsStudy" vs
      WHERE vs."ID" = p_raw_id::integer
      LIMIT 1;
      IF v_meta_id IS NOT NULL THEN
        RETURN v_meta_id;
      END IF;
    END IF;
  END IF;

  RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_resolve_sequencing_run_meta_id(p_raw_id bigint)
RETURNS integer
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, "Meta", wf, pg_temp
AS $$
DECLARE
  v_meta_id integer;
BEGIN
  IF p_raw_id IS NULL THEN
    RETURN NULL;
  END IF;

  IF to_regclass('omics_clinical.wf_meta_object_link') IS NOT NULL THEN
    SELECT l.meta_obj_id INTO v_meta_id
    FROM omics_clinical.wf_meta_object_link l
    WHERE l.source_node_execution_id = p_raw_id
      AND l.class_name = 'omics/SequencingRun'
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;
  END IF;

  IF to_regclass('"Meta"."VOmicsSequencingRun"') IS NOT NULL THEN
    SELECT sr."ID"::integer INTO v_meta_id
    FROM "Meta"."VOmicsSequencingRun" sr
    WHERE NULLIF(btrim(COALESCE(sr.source_node_execution_id::text, '')), '')::bigint = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;

    IF p_raw_id BETWEEN 1 AND 2147483647 AND (
      to_regclass('wf.node_execution') IS NULL
      OR NOT EXISTS (SELECT 1 FROM wf.node_execution ne WHERE ne.id = p_raw_id)
    ) THEN
      SELECT sr."ID"::integer INTO v_meta_id
      FROM "Meta"."VOmicsSequencingRun" sr
      WHERE sr."ID" = p_raw_id::integer
      LIMIT 1;
      IF v_meta_id IS NOT NULL THEN
        RETURN v_meta_id;
      END IF;
    END IF;
  END IF;

  RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_resolve_sample_meta_id(p_raw_id integer)
RETURNS integer
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
AS $$
DECLARE
  v_meta_id integer;
BEGIN
  IF p_raw_id IS NULL THEN
    RETURN NULL;
  END IF;

  SELECT s."MetaObjectID" INTO v_meta_id
  FROM portal."Samples" s
  WHERE s."ID" = p_raw_id;
  IF FOUND THEN
    RETURN v_meta_id;
  END IF;

  IF to_regclass('"Meta"."VOmicsSample"') IS NOT NULL THEN
    SELECT ms."ID"::integer INTO v_meta_id
    FROM "Meta"."VOmicsSample" ms
    WHERE NULLIF(btrim(COALESCE(ms.legacy_sample_id::text, '')), '')::integer = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;

    SELECT ms."ID"::integer INTO v_meta_id
    FROM "Meta"."VOmicsSample" ms
    WHERE ms."ID" = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;
  END IF;

  RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_resolve_lab_batch_meta_id(p_raw_id integer)
RETURNS integer
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
AS $$
DECLARE
  v_meta_id integer;
BEGIN
  IF p_raw_id IS NULL THEN
    RETURN NULL;
  END IF;

  SELECT b."MetaObjectID" INTO v_meta_id
  FROM portal."Batches" b
  WHERE b."ID" = p_raw_id;
  IF FOUND THEN
    RETURN v_meta_id;
  END IF;

  IF to_regclass('"Meta"."VOmicsLabBatch"') IS NOT NULL THEN
    SELECT mb."ID"::integer INTO v_meta_id
    FROM "Meta"."VOmicsLabBatch" mb
    WHERE NULLIF(btrim(COALESCE(mb.legacy_batch_id::text, '')), '')::integer = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;

    SELECT mb."ID"::integer INTO v_meta_id
    FROM "Meta"."VOmicsLabBatch" mb
    WHERE mb."ID" = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;
  END IF;

  RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_resolve_customer_meta_id(p_raw_id integer)
RETURNS integer
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
AS $$
DECLARE
  v_meta_id integer;
BEGIN
  IF p_raw_id IS NULL THEN
    RETURN NULL;
  END IF;

  SELECT c."MetaObjectID" INTO v_meta_id
  FROM portal."Customers" c
  WHERE c."ID" = p_raw_id;
  IF FOUND THEN
    RETURN v_meta_id;
  END IF;

  IF to_regclass('"Meta"."VOmicsCustomer"') IS NOT NULL THEN
    SELECT mc."ID"::integer INTO v_meta_id
    FROM "Meta"."VOmicsCustomer" mc
    WHERE NULLIF(btrim(COALESCE(mc.legacy_customer_id::text, '')), '')::integer = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;

    SELECT mc."ID"::integer INTO v_meta_id
    FROM "Meta"."VOmicsCustomer" mc
    WHERE mc."ID" = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;
  END IF;

  RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_resolve_patient_meta_id(p_raw_id integer)
RETURNS integer
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
AS $$
DECLARE
  v_meta_id integer;
BEGIN
  IF p_raw_id IS NULL THEN
    RETURN NULL;
  END IF;

  SELECT p."MetaObjectID" INTO v_meta_id
  FROM portal."Patients" p
  WHERE p."ID" = p_raw_id;
  IF FOUND THEN
    RETURN v_meta_id;
  END IF;

  IF to_regclass('"Meta"."VOmicsPatient"') IS NOT NULL THEN
    SELECT mp."ID"::integer INTO v_meta_id
    FROM "Meta"."VOmicsPatient" mp
    WHERE NULLIF(btrim(COALESCE(mp.legacy_patient_id::text, '')), '')::integer = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;

    SELECT mp."ID"::integer INTO v_meta_id
    FROM "Meta"."VOmicsPatient" mp
    WHERE mp."ID" = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;
  END IF;

  RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_resolve_disease_meta_id(p_raw_id integer)
RETURNS integer
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
AS $$
DECLARE
  v_meta_id integer;
BEGIN
  IF p_raw_id IS NULL THEN
    RETURN NULL;
  END IF;

  SELECT d."MetaObjectID" INTO v_meta_id
  FROM portal."Diseases" d
  WHERE d."ID" = p_raw_id;
  IF FOUND THEN
    RETURN v_meta_id;
  END IF;

  IF to_regclass('"Meta"."VOmicsDisease"') IS NOT NULL THEN
    SELECT md."ID"::integer INTO v_meta_id
    FROM "Meta"."VOmicsDisease" md
    WHERE NULLIF(btrim(COALESCE(md.legacy_disease_id::text, '')), '')::integer = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;

    SELECT md."ID"::integer INTO v_meta_id
    FROM "Meta"."VOmicsDisease" md
    WHERE md."ID" = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;
  END IF;

  RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_resolve_institution_meta_id(p_raw_id integer)
RETURNS integer
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
AS $$
DECLARE
  v_meta_id integer;
BEGIN
  IF p_raw_id IS NULL THEN
    RETURN NULL;
  END IF;

  SELECT i."MetaObjectID" INTO v_meta_id
  FROM portal."Institutions" i
  WHERE i."ID" = p_raw_id;
  IF FOUND THEN
    RETURN v_meta_id;
  END IF;

  IF to_regclass('"Meta"."VOmicsInstitution"') IS NOT NULL THEN
    SELECT mi."ID"::integer INTO v_meta_id
    FROM "Meta"."VOmicsInstitution" mi
    WHERE NULLIF(btrim(COALESCE(mi.legacy_institution_id::text, '')), '')::integer = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;

    SELECT mi."ID"::integer INTO v_meta_id
    FROM "Meta"."VOmicsInstitution" mi
    WHERE mi."ID" = p_raw_id
    LIMIT 1;
    IF v_meta_id IS NOT NULL THEN
      RETURN v_meta_id;
    END IF;
  END IF;

  RETURN NULL;
END;
$$;

REVOKE ALL ON FUNCTION omics_clinical.fn_resolve_study_meta_id(bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_resolve_sequencing_run_meta_id(bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_resolve_sample_meta_id(integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_resolve_lab_batch_meta_id(integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_resolve_customer_meta_id(integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_resolve_patient_meta_id(integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_resolve_disease_meta_id(integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_resolve_institution_meta_id(integer) FROM PUBLIC;

DROP FUNCTION IF EXISTS omics_clinical.fn_semantic_lab_batch_list(integer, jsonb, integer);

CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_lab_batch_list(
  p_user_id integer,
  p_params jsonb,
  p_limit integer
)
RETURNS TABLE (
  lab_batch_id integer,
  name text,
  lab_id integer
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
AS $$
DECLARE
  v_lab_id integer;
  v_lim integer;
BEGIN
  IF p_user_id IS NULL THEN
    RETURN;
  END IF;
  v_lab_id := NULLIF(btrim(COALESCE(p_params->>'lab_id', '')), '')::integer;
  v_lim := GREATEST(0, COALESCE(p_limit, 500));

  IF to_regclass('"Meta"."VOmicsLabBatch"') IS NOT NULL THEN
    RETURN QUERY
    SELECT
      COALESCE(v.legacy_batch_id, v."ID")::integer AS lab_batch_id,
      v.name::text AS name,
      v.lab_id::integer AS lab_id
    FROM "Meta"."VOmicsLabBatch" v
    WHERE (v_lab_id IS NULL OR v.lab_id = v_lab_id)
    ORDER BY COALESCE(v.legacy_batch_id, v."ID")
    LIMIT v_lim;
    RETURN;
  END IF;

  RETURN QUERY
  SELECT b."ID"::integer, b."Name"::text, b."LabID"::integer
  FROM portal."Batches" b
  WHERE (v_lab_id IS NULL OR b."LabID" = v_lab_id)
  ORDER BY b."ID"
  LIMIT v_lim;
END;
$$;

DROP FUNCTION IF EXISTS omics_clinical.fn_semantic_study_list(integer, jsonb, integer);

CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_study_list(
  p_user_id integer,
  p_params jsonb,
  p_limit integer
)
RETURNS TABLE (
  study_id integer,
  name text,
  description text,
  cfg_study_row_id integer,
  status text,
  study_version text,
  customer_id integer,
  run_count integer,
  first_run_started_at_utc text,
  last_run_completed_at_utc text
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", cfg, pg_temp
AS $$
DECLARE
  v_customer_id integer;
  v_status text;
  v_lim integer;
BEGIN
  IF p_user_id IS NULL THEN
    RETURN;
  END IF;
  v_customer_id := NULLIF(btrim(COALESCE(p_params->>'customer_id', '')), '')::integer;
  v_status := NULLIF(btrim(COALESCE(p_params->>'status', '')), '');
  v_lim := GREATEST(0, COALESCE(p_limit, 500));

  IF to_regclass('"Meta"."VOmicsStudy"') IS NOT NULL THEN
    RETURN QUERY
    SELECT
      r.study_id,
      r.name,
      r.description,
      r.cfg_study_row_id,
      r.status,
      r.study_version,
      r.customer_id,
      r.run_count,
      r.first_run_started_at_utc,
      r.last_run_completed_at_utc
    FROM (
      SELECT
        v."ID"::integer AS study_id,
        v.name::text AS name,
        v.description::text AS description,
        NULLIF(btrim(COALESCE(v.cfg_study_row_id::text, '')), '')::integer AS cfg_study_row_id,
        v.status::text AS status,
        v.study_version::text AS study_version,
        NULLIF(btrim(COALESCE(v.customer_id::text, '')), '')::integer AS raw_customer_id,
        omics_clinical.fn_resolve_customer_meta_id(
          NULLIF(btrim(COALESCE(v.customer_id::text, '')), '')::integer
        ) AS customer_id,
        NULLIF(btrim(COALESCE(v.run_count::text, '')), '')::integer AS run_count,
        v.first_run_started_at_utc::text AS first_run_started_at_utc,
        v.last_run_completed_at_utc::text AS last_run_completed_at_utc
      FROM "Meta"."VOmicsStudy" v
    ) r
    WHERE (v_customer_id IS NULL OR r.customer_id = v_customer_id)
      AND (v_status IS NULL OR r.status = v_status)
      AND (
        r.raw_customer_id IS NULL
        OR EXISTS (
          SELECT 1
          FROM portal."Customers" c
          WHERE (c."ID" = r.raw_customer_id OR c."MetaObjectID" = r.raw_customer_id)
            AND omics_clinical.fn_user_can_access_organization(p_user_id, c."OrganizationID")
        )
      )
    ORDER BY r.study_id
    LIMIT v_lim;
    RETURN;
  END IF;

  RETURN QUERY
  SELECT
    s.id::integer,
    s.name::text,
    NULLIF(btrim(COALESCE(s.document_json->>'description', '')), '')::text,
    s.id::integer,
    s.status::text,
    s.version::text,
    NULL::integer,
    0::integer,
    NULL::text,
    NULL::text
  FROM cfg.study s
  WHERE (v_status IS NULL OR s.status = v_status)
    AND v_customer_id IS NULL
  ORDER BY s.id
  LIMIT v_lim;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_study_request_start(
  p_user_id integer,
  p_params jsonb,
  p_limit integer
)
RETURNS TABLE (
  request_id integer,
  status text,
  study_row_id integer,
  stage text,
  workflow_version_id integer
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, cfg, wf, pg_temp
AS $$
DECLARE
  v_study_row_id bigint;
  v_stage text;
  v_wf_version_id bigint;
  v_pipeline_profile_id bigint;
  v_assay_procedure_id bigint;
  v_site_id bigint;
  v_storage_profile_id bigint;
  v_created_by text;
  v_request_json jsonb;
BEGIN
  IF p_user_id IS NULL THEN
    PERFORM portal.fn_semantic_raise('GS401', 'authenticated user required');
  END IF;

  v_study_row_id := NULLIF(btrim(COALESCE(p_params->>'study_row_id', '')), '')::bigint;
  v_stage := COALESCE(NULLIF(btrim(COALESCE(p_params->>'stage', '')), ''), 'sample_prep');
  v_wf_version_id := NULLIF(btrim(COALESCE(p_params->>'workflow_version_id', '')), '')::bigint;
  v_pipeline_profile_id := NULLIF(btrim(COALESCE(p_params->>'pipeline_profile_id', '')), '')::bigint;
  v_assay_procedure_id := NULLIF(btrim(COALESCE(p_params->>'assay_procedure_id', '')), '')::bigint;
  v_site_id := NULLIF(btrim(COALESCE(p_params->>'site_id', '')), '')::bigint;
  v_storage_profile_id := NULLIF(btrim(COALESCE(p_params->>'storage_profile_id', '')), '')::bigint;
  v_created_by := COALESCE(
    NULLIF(btrim(COALESCE(p_params->>'created_by', '')), ''),
    'user:' || p_user_id::text
  );

  v_request_json := jsonb_strip_nulls(jsonb_build_object(
    'sample_ids', CASE
      WHEN jsonb_typeof(p_params->'sample_ids') = 'array' THEN p_params->'sample_ids'
      ELSE NULL
    END,
    'requested_by_user_id', p_user_id,
    'requested_at_utc', to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
  ));

  RETURN QUERY
  SELECT
    r.request_id::integer,
    r.status::text,
    r.study_row_id::integer,
    r.stage::text,
    r.workflow_version_id::integer
  FROM portal.sp_request_study_start(
    v_study_row_id,
    v_stage,
    v_wf_version_id,
    v_request_json,
    v_pipeline_profile_id,
    v_assay_procedure_id,
    v_site_id,
    v_storage_profile_id,
    v_created_by,
    NULL
  ) r
  LIMIT GREATEST(1, COALESCE(p_limit, 1));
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
  ingested_at_utc text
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
    r.ingested_at_utc
  FROM (
    SELECT
      v."ID"::integer AS sequencing_run_id,
      NULLIF(btrim(COALESCE(v.source_node_execution_id::text, '')), '')::integer AS source_node_execution_id,
      NULLIF(btrim(COALESCE(v.workflow_instance_id::text, '')), '')::integer AS workflow_instance_id,
      v.sample_name::text AS sample_name,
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
      v.ingested_at_utc::text AS ingested_at_utc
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
  completed_at_utc text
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
    r.completed_at_utc
  FROM (
    SELECT
      v."ID"::integer AS alignment_result_id,
      NULLIF(btrim(COALESCE(v.source_node_execution_id::text, '')), '')::integer AS source_node_execution_id,
      NULLIF(btrim(COALESCE(v.workflow_instance_id::text, '')), '')::integer AS workflow_instance_id,
      v.sample_name::text AS sample_name,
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
      v.completed_at_utc::text AS completed_at_utc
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

REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_lab_batch_list(integer, jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_study_list(integer, jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_study_request_start(integer, jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_sequencing_run_list(integer, jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_alignment_result_list(integer, jsonb, integer) FROM PUBLIC;

DO $phase4_grants$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'goliath_portal') THEN
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_lab_batch_list(integer, jsonb, integer) TO goliath_portal;
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_study_list(integer, jsonb, integer) TO goliath_portal;
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_study_request_start(integer, jsonb, integer) TO goliath_portal;
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_sequencing_run_list(integer, jsonb, integer) TO goliath_portal;
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_alignment_result_list(integer, jsonb, integer) TO goliath_portal;
  END IF;
END
$phase4_grants$;

-- ---------------------------------------------------------------------------
-- 3. Bind study.request_start (sp_request_study_start) as typed Meta.Methods
--    and portal.semantic_action_binding (zero raw JSON parameters)
-- ---------------------------------------------------------------------------
DO $phase4_study_start_action$
DECLARE
  v_action_id bigint;
  v_study_entity_id integer;
  v_schema jsonb := '{
    "type": "object",
    "additionalProperties": false,
    "required": ["study_row_id", "stage", "workflow_version_id"],
    "properties": {
      "study_row_id": {
        "type": "integer",
        "title": "Study",
        "description": "Published cfg.study row ID to enqueue.",
        "x-goliath-relation": {"entity": "omics.study", "class": "omics/Study", "key": "cfg_study_row_id"}
      },
      "stage": {
        "type": "string",
        "title": "Stage",
        "enum": ["sample_prep", "study_validation"],
        "default": "sample_prep",
        "description": "Workflow stage to enqueue via portal.sp_request_study_start."
      },
      "workflow_version_id": {
        "type": "integer",
        "title": "Workflow version",
        "description": "Active published workflow version ID matching the selected stage."
      },
      "pipeline_profile_id": {
        "type": ["integer", "null"],
        "title": "Pipeline profile"
      },
      "assay_procedure_id": {
        "type": ["integer", "null"],
        "title": "Assay procedure"
      },
      "site_id": {
        "type": ["integer", "null"],
        "title": "Site"
      },
      "storage_profile_id": {
        "type": ["integer", "null"],
        "title": "Storage profile"
      },
      "sample_ids": {
        "type": ["array", "null"],
        "title": "Samples",
        "items": {"type": "integer"}
      }
    }
  }'::jsonb;
BEGIN
  IF to_regclass('wf.workflow_action') IS NOT NULL THEN
    INSERT INTO wf.workflow_action (
      action_name,
      display_name,
      execution_mode,
      namespace,
      level,
      exposure
    )
    VALUES (
      'study.request_start',
      'Request study start',
      'in_process',
      'omics',
      'domain',
      'rbac'
    )
    ON CONFLICT (action_name) DO UPDATE SET
      display_name = EXCLUDED.display_name,
      namespace = EXCLUDED.namespace
    RETURNING id INTO v_action_id;

    IF v_action_id IS NULL THEN
      SELECT a.id INTO v_action_id
      FROM wf.workflow_action a
      WHERE a.action_name = 'study.request_start'
      LIMIT 1;
    END IF;

    IF v_action_id IS NOT NULL AND to_regclass('wf.workflow_action_schema') IS NOT NULL THEN
      INSERT INTO wf.workflow_action_schema (
        workflow_action_id,
        direction,
        schema_json,
        schema_id,
        schema_version,
        content_hash
      )
      VALUES (
        v_action_id,
        'input',
        v_schema,
        'goliath.actions/omics/study.request_start/input/1',
        '1',
        md5(v_schema::text)
      )
      ON CONFLICT (workflow_action_id, direction) DO UPDATE SET
        schema_json = EXCLUDED.schema_json,
        schema_id = EXCLUDED.schema_id,
        content_hash = EXCLUDED.content_hash,
        updated_at_utc = now();
    END IF;
  END IF;

  IF to_regprocedure('"Meta".sp_meta_upsert_action_method(text,text,text,text)') IS NOT NULL
     AND EXISTS (SELECT 1 FROM "Meta"."Classes" WHERE "Name" = 'omics/Study') THEN
    PERFORM "Meta".sp_meta_upsert_action_method(
      'omics/Study',
      'request_study_start',
      'study.request_start',
      'Queue a typed study workflow start via portal.sp_request_study_start.'
    );
  END IF;

  IF v_action_id IS NOT NULL AND to_regclass('portal.semantic_entity') IS NOT NULL THEN
    SELECT e.id INTO v_study_entity_id
    FROM portal.semantic_entity e
    WHERE e.namespace = 'omics' AND e.code = 'study'
    LIMIT 1;

    IF v_study_entity_id IS NOT NULL THEN
      UPDATE wf.workflow_action
      SET semantic_entity_id = v_study_entity_id
      WHERE id = v_action_id
        AND semantic_entity_id IS DISTINCT FROM v_study_entity_id;

      IF to_regclass('portal.semantic_action_binding') IS NOT NULL THEN
        INSERT INTO portal.semantic_action_binding (workflow_action_id, entity_id)
        VALUES (v_action_id, v_study_entity_id)
        ON CONFLICT (workflow_action_id, entity_id) DO NOTHING;
      END IF;
    END IF;
  END IF;
END
$phase4_study_start_action$;

-- ---------------------------------------------------------------------------
-- 4. Seed Meta.MetaLinks across Customer -> Study -> Patient/Sample ->
--    LabBatch -> SequencingRun -> AlignmentResult (idempotent)
-- ---------------------------------------------------------------------------
DO $phase4_meta_links$
DECLARE
  v_spec record;
  v_src_id integer;
  v_tgt_id integer;
  v_link_id integer;
  v_inv_id integer;
BEGIN
  IF to_regclass('"Meta"."MetaLinks"') IS NULL THEN
    RAISE NOTICE 'Meta.MetaLinks missing; skipping omics MetaLinks seed';
    RETURN;
  END IF;

  CREATE TEMP TABLE _omics_meta_links (
    src_class text NOT NULL,
    link_name text NOT NULL,
    tgt_class text NOT NULL,
    min_card integer NOT NULL,
    max_card integer NULL,
    is_hierarchical boolean NOT NULL,
    inverse_name text NULL
  ) ON COMMIT DROP;

  INSERT INTO _omics_meta_links (
    src_class, link_name, tgt_class, min_card, max_card, is_hierarchical, inverse_name
  ) VALUES
    ('omics/Customer',        'studies',           'omics/Study',           0, NULL, true,  'customer'),
    ('omics/Study',           'customer',          'omics/Customer',        0, 1,    false, 'studies'),
    ('omics/Customer',        'samples',           'omics/Sample',          0, NULL, true,  'customer'),
    ('omics/Sample',          'customer',          'omics/Customer',        0, 1,    false, 'samples'),
    ('omics/Institution',     'patients',          'omics/Patient',         0, NULL, false, 'institution'),
    ('omics/Patient',         'institution',       'omics/Institution',     0, 1,    false, 'patients'),
    ('omics/Patient',         'samples',           'omics/Sample',          0, NULL, true,  'patient'),
    ('omics/Sample',          'patient',           'omics/Patient',         1, 1,    false, 'samples'),
    ('omics/Disease',         'parent_disease',    'omics/Disease',         0, 1,    true,  NULL),
    ('omics/Sample',          'disease',           'omics/Disease',         0, 1,    false, NULL),
    ('omics/Study',           'samples',           'omics/Sample',          0, NULL, false, 'studies'),
    ('omics/Sample',          'studies',           'omics/Study',           0, NULL, false, 'samples'),
    ('omics/Sample',          'lab_batches',       'omics/LabBatch',        0, NULL, false, 'samples'),
    ('omics/LabBatch',        'samples',           'omics/Sample',          0, NULL, false, 'lab_batches'),
    ('omics/Lab',             'lab_batches',       'omics/LabBatch',        0, NULL, true,  'lab'),
    ('omics/LabBatch',        'lab',               'omics/Lab',             0, 1,    false, 'lab_batches'),
    ('omics/LabBatch',        'sequencing_runs',   'omics/SequencingRun',   0, NULL, true,  'lab_batch'),
    ('omics/SequencingRun',   'lab_batch',         'omics/LabBatch',        0, 1,    false, 'sequencing_runs'),
    ('omics/Study',           'sequencing_runs',   'omics/SequencingRun',   0, NULL, true,  'study'),
    ('omics/SequencingRun',   'study',             'omics/Study',           0, 1,    false, 'sequencing_runs'),
    ('omics/Sample',          'sequencing_runs',   'omics/SequencingRun',   0, NULL, false, 'sample'),
    ('omics/SequencingRun',   'sample',            'omics/Sample',          0, 1,    false, 'sequencing_runs'),
    ('omics/SequencingRun',   'alignment_results', 'omics/AlignmentResult', 0, NULL, true,  'sequencing_run'),
    ('omics/AlignmentResult', 'sequencing_run',    'omics/SequencingRun',   0, 1,    false, 'alignment_results'),
    ('omics/Study',           'alignment_results', 'omics/AlignmentResult', 0, NULL, false, 'study'),
    ('omics/AlignmentResult', 'study',             'omics/Study',           0, 1,    false, 'alignment_results'),
    ('omics/Sample',          'alignment_results', 'omics/AlignmentResult', 0, NULL, false, 'sample'),
    ('omics/AlignmentResult', 'sample',            'omics/Sample',          0, 1,    false, 'alignment_results');

  FOR v_spec IN SELECT * FROM _omics_meta_links
  LOOP
    SELECT c."ID" INTO v_src_id FROM "Meta"."Classes" c WHERE c."Name" = v_spec.src_class;
    SELECT c."ID" INTO v_tgt_id FROM "Meta"."Classes" c WHERE c."Name" = v_spec.tgt_class;
    IF v_src_id IS NULL OR v_tgt_id IS NULL THEN
      CONTINUE;
    END IF;

    INSERT INTO "Meta"."MetaLinks" (
      "ClassID", "Name", "TargetClassID", "MinCard", "MaxCard", "IsHierarchical"
    )
    VALUES (
      v_src_id, v_spec.link_name, v_tgt_id, v_spec.min_card, v_spec.max_card, v_spec.is_hierarchical
    )
    ON CONFLICT ("ClassID", "Name") DO UPDATE SET
      "TargetClassID" = EXCLUDED."TargetClassID",
      "MinCard" = EXCLUDED."MinCard",
      "MaxCard" = EXCLUDED."MaxCard",
      "IsHierarchical" = EXCLUDED."IsHierarchical";
  END LOOP;

  -- Wire InverseID pairs once all links exist.
  FOR v_spec IN SELECT * FROM _omics_meta_links WHERE inverse_name IS NOT NULL
  LOOP
    SELECT ml."ID" INTO v_link_id
    FROM "Meta"."MetaLinks" ml
    JOIN "Meta"."Classes" c ON c."ID" = ml."ClassID"
    WHERE c."Name" = v_spec.src_class AND ml."Name" = v_spec.link_name;

    SELECT ml."ID" INTO v_inv_id
    FROM "Meta"."MetaLinks" ml
    JOIN "Meta"."Classes" c ON c."ID" = ml."ClassID"
    WHERE c."Name" = v_spec.tgt_class AND ml."Name" = v_spec.inverse_name;

    IF v_link_id IS NOT NULL AND v_inv_id IS NOT NULL THEN
      UPDATE "Meta"."MetaLinks"
      SET "InverseID" = v_inv_id
      WHERE "ID" = v_link_id
        AND "InverseID" IS DISTINCT FROM v_inv_id;
    END IF;
  END LOOP;

  IF to_regprocedure('"Meta".sp_semantic_sync_meta_links(text)') IS NOT NULL THEN
    PERFORM "Meta".sp_semantic_sync_meta_links('omics');
  END IF;
END
$phase4_meta_links$;

-- ---------------------------------------------------------------------------
-- 5. Entity-bound platform/EntityDashboardTemplate bindings (SSE real-time)
-- ---------------------------------------------------------------------------
DO $phase4_dashboards$
DECLARE
  v_tpl_cls integer;
  v_obj_id integer;
  v_tpl record;
  v_doc jsonb;
BEGIN
  SELECT c."ID" INTO v_tpl_cls
  FROM "Meta"."Classes" c
  WHERE c."Name" = 'platform/EntityDashboardTemplate'
  LIMIT 1;

  IF v_tpl_cls IS NULL THEN
    RAISE NOTICE 'platform/EntityDashboardTemplate missing; skipping omics entity dashboard bindings';
    RETURN;
  END IF;

  CREATE TEMP TABLE _omics_dashboard_templates (
    template_key text NOT NULL,
    label text NOT NULL,
    description text NOT NULL,
    entity_code text NOT NULL,
    state_attr text NOT NULL,
    results_rel text NOT NULL,
    max_rows integer NOT NULL
  ) ON COMMIT DROP;

  INSERT INTO _omics_dashboard_templates (
    template_key, label, description, entity_code, state_attr, results_rel, max_rows
  ) VALUES
    (
      'omics_study_operations',
      'Study Operations & Live Runs',
      'Live study status breakdown, SSE workflow run monitor, recent runs, and sequencing run outputs.',
      'study',
      'status',
      'sequencing_runs',
      50
    ),
    (
      'omics_lab_batch_operations',
      'Lab Batch Operations & Sequencing Runs',
      'Lab batch counts by lab, live SSE workflow monitor, recent batch runs, and produced sequencing runs.',
      'lab_batch',
      'lab_id',
      'sequencing_runs',
      50
    ),
    (
      'omics_sequencing_run_operations',
      'Sequencing Run Monitor & Alignments',
      'Sequencing runs by study, real-time SSE pipeline monitor, recent runs, and downstream alignment results.',
      'sequencing_run',
      'study_id',
      'alignment_results',
      50
    ),
    (
      'omics_alignment_result_operations',
      'Alignment & QC Results Monitor',
      'Alignment results by engine, live SSE monitor, recent workflow executions, and linked sequencing runs.',
      'alignment_result',
      'align_engine',
      'sequencing_run',
      50
    );

  FOR v_tpl IN SELECT * FROM _omics_dashboard_templates
  LOOP
    v_doc := jsonb_build_object(
      'Label', v_tpl.label,
      'Description', v_tpl.description,
      'Visibility', 'organization',
      'TemplateKey', v_tpl.template_key,
      'EntityNamespace', 'omics',
      'EntityCode', v_tpl.entity_code,
      'StateAttributeCode', v_tpl.state_attr,
      'ResultsRelationCode', v_tpl.results_rel,
      'RefreshMode', 'sse',
      'ShowCountsByState', true,
      'ShowRecentRuns', true,
      'ShowLiveMonitor', true,
      'ShowResultsPanel', true,
      'MaxRows', v_tpl.max_rows
    );

    SELECT o."ID" INTO v_obj_id
    FROM "Meta"."Objs" o
    JOIN "Meta"."ObjValues" ov ON ov."ObjID" = o."ID" AND ov."ClassID" = v_tpl_cls
    WHERE o."ClassID" = v_tpl_cls
      AND ov."Data"->>'TemplateKey' = v_tpl.template_key
    LIMIT 1;

    IF v_obj_id IS NULL THEN
      PERFORM "Meta".sp_obj_insert(v_tpl_cls, v_doc);
    ELSE
      PERFORM "Meta".sp_obj_update(v_obj_id, v_doc);
    END IF;
  END LOOP;
END
$phase4_dashboards$;
