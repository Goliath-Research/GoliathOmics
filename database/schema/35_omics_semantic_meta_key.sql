-- 35_omics_semantic_meta_key.sql
--
-- Expose real `"Meta"."Objs"."ID"` (`meta_object_id`) on all legacy-keyed omics semantic
-- list functions and register the `role = 'meta_key'` semantic attribute per GoliathApp PR #168.
--
-- Legacy-keyed entities covered:
--   customer, disease, patient, sample, lab_batch, institution
--
-- Direct Meta-keyed entities (study, sequencing_run, alignment_result) already return v."ID".
-- Non-Meta entities (group, lab, lab_reagent) have no MetaObjectID column.
--
-- Idempotent, upsert-only (no data deletes), UTC timestamps preserved.

SET client_min_messages = warning;

CREATE SCHEMA IF NOT EXISTS omics_clinical;

-- ---------------------------------------------------------------------------
-- 1. Update fn_semantic_*_list for all 6 legacy-keyed entities to return
--    meta_object_id (legacy row's MetaObjectID, NULL when unmapped).
--    Base portal tables are queried directly so earlier schema files'
--    omics_clinical.v_* views remain column-compatible on re-apply.
-- ---------------------------------------------------------------------------
DROP FUNCTION IF EXISTS omics_clinical.fn_semantic_disease_list(integer, jsonb, integer);

CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_disease_list(
  p_user_id integer,
  p_params jsonb,
  p_limit integer
)
RETURNS TABLE (
  disease_id integer,
  name text,
  parent_id integer,
  meta_object_id integer
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_parent_id integer;
  v_lim integer;
BEGIN
  IF p_user_id IS NULL THEN
    RETURN;
  END IF;
  v_parent_id := NULLIF(p_params->>'parent_id', '')::integer;
  v_lim := GREATEST(0, COALESCE(p_limit, 500));
  IF omics_clinical.fn_meta_read_from_meta('disease') THEN
    RETURN QUERY
    SELECT r.disease_id, r.name, r.parent_id, r.meta_object_id
    FROM (
      SELECT
        COALESCE((m.legacy_disease_id)::integer, d."ID") AS disease_id,
        COALESCE(m.name::text, d."Name"::text) AS name,
        omics_clinical.fn_resolve_disease_meta_id(
          COALESCE(m.parent_id::integer, d."ParentID")
        ) AS parent_id,
        COALESCE(m."ID", d."MetaObjectID")::integer AS meta_object_id
      FROM portal."Diseases" d
      LEFT JOIN "Meta"."VOmicsDisease" m ON m."ID" = d."MetaObjectID"
    ) r
    WHERE (v_parent_id IS NULL OR r.parent_id = v_parent_id)
    ORDER BY r.disease_id
    LIMIT v_lim;
  ELSE
    RETURN QUERY
    SELECT r.disease_id, r.name, r.parent_id, r.meta_object_id
    FROM (
      SELECT
        d."ID" AS disease_id,
        d."Name"::text AS name,
        omics_clinical.fn_resolve_disease_meta_id(d."ParentID") AS parent_id,
        d."MetaObjectID" AS meta_object_id
      FROM portal."Diseases" d
    ) r
    WHERE (v_parent_id IS NULL OR r.parent_id = v_parent_id)
    ORDER BY r.disease_id
    LIMIT v_lim;
  END IF;
END;
$$;

DROP FUNCTION IF EXISTS omics_clinical.fn_semantic_customer_list(integer, jsonb, integer);

CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_customer_list(
  p_user_id integer,
  p_params jsonb,
  p_limit integer
)
RETURNS TABLE (
  customer_id integer,
  name text,
  organization_id integer,
  meta_object_id integer
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_org_id integer;
  v_lim integer;
BEGIN
  IF p_user_id IS NULL THEN
    RETURN;
  END IF;
  v_org_id := NULLIF(p_params->>'organization_id', '')::integer;
  IF v_org_id IS NOT NULL
    AND NOT omics_clinical.fn_user_can_access_organization(p_user_id, v_org_id) THEN
    PERFORM portal.fn_semantic_raise('GS403', 'organization scope denied');
  END IF;
  v_lim := GREATEST(0, COALESCE(p_limit, 500));
  IF omics_clinical.fn_meta_read_from_meta('customer') THEN
    RETURN QUERY
    SELECT
      COALESCE((m.legacy_customer_id)::integer, c."ID") AS customer_id,
      COALESCE(m.name::text, c."Name"::text) AS name,
      COALESCE(m.organization_id::integer, c."OrganizationID") AS organization_id,
      COALESCE(m."ID", c."MetaObjectID")::integer AS meta_object_id
    FROM portal."Customers" c
    LEFT JOIN "Meta"."VOmicsCustomer" m ON m."ID" = c."MetaObjectID"
    WHERE COALESCE(m.organization_id::integer, c."OrganizationID")
        = ANY (portal.fn_semantic_user_organization_ids(p_user_id))
      AND (
        v_org_id IS NULL
        OR COALESCE(m.organization_id::integer, c."OrganizationID") = v_org_id
      )
    ORDER BY COALESCE(m.name::text, c."Name"::text)
    LIMIT v_lim;
  ELSE
    RETURN QUERY
    SELECT
      c."ID" AS customer_id,
      c."Name"::text AS name,
      c."OrganizationID" AS organization_id,
      c."MetaObjectID" AS meta_object_id
    FROM portal."Customers" c
    WHERE c."OrganizationID" = ANY (portal.fn_semantic_user_organization_ids(p_user_id))
      AND (v_org_id IS NULL OR c."OrganizationID" = v_org_id)
    ORDER BY c."Name"::text
    LIMIT v_lim;
  END IF;
END;
$$;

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
  meta_object_id integer
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_institution_id integer;
  v_lim integer;
BEGIN
  IF p_user_id IS NULL THEN
    RETURN;
  END IF;
  v_institution_id := NULLIF(p_params->>'institution_id', '')::integer;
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
    r.meta_object_id
  FROM (
    SELECT
      p."ID" AS patient_id,
      p."Name"::text AS name,
      omics_clinical.fn_resolve_institution_meta_id(p."InstitutionID") AS institution_id,
      p."Sex"::text AS sex,
      p."YearBorn" AS year_born,
      p."Race"::text AS race,
      p."Ethnicity"::text AS ethnicity,
      p."ExternalID"::text AS external_id,
      p."MetaObjectID" AS meta_object_id
    FROM portal."Patients" p
  ) r
  WHERE (v_institution_id IS NULL OR r.institution_id = v_institution_id)
  ORDER BY r.patient_id
  LIMIT v_lim;
END;
$$;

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
  age numeric,
  bmi double precision,
  stage text,
  meta_object_id integer
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_patient_id integer;
  v_customer_id integer;
  v_disease_id integer;
  v_group_id integer;
  v_lim integer;
BEGIN
  IF p_user_id IS NULL THEN
    RETURN;
  END IF;
  v_patient_id := NULLIF(p_params->>'patient_id', '')::integer;
  v_customer_id := NULLIF(p_params->>'customer_id', '')::integer;
  v_disease_id := NULLIF(p_params->>'disease_id', '')::integer;
  v_group_id := NULLIF(p_params->>'group_id', '')::integer;
  IF v_customer_id IS NOT NULL
    AND EXISTS (
      SELECT 1
      FROM portal."Customers" c
      WHERE c."MetaObjectID" = v_customer_id
        AND NOT omics_clinical.fn_user_can_access_organization(p_user_id, c."OrganizationID")
    ) THEN
    PERFORM portal.fn_semantic_raise('GS403', 'customer scope denied');
  END IF;
  v_lim := GREATEST(0, COALESCE(p_limit, 500));
  IF omics_clinical.fn_meta_read_from_meta('sample') THEN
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
      r.meta_object_id
    FROM (
      SELECT
        COALESCE((m.legacy_sample_id)::integer, s."ID") AS sample_id,
        COALESCE(m.customer_id::integer, s."CustomerID") AS raw_customer_id,
        omics_clinical.fn_resolve_patient_meta_id(
          COALESCE(m.patient_id::integer, s."PatientID")
        ) AS patient_id,
        omics_clinical.fn_resolve_customer_meta_id(
          COALESCE(m.customer_id::integer, s."CustomerID")
        ) AS customer_id,
        omics_clinical.fn_resolve_disease_meta_id(
          COALESCE(m.disease_id::integer, s."DiseaseID")
        ) AS disease_id,
        COALESCE(m.sample_name::text, s."SampleName"::text) AS sample_name,
        COALESCE(m.age::numeric, s."Age"::numeric) AS age,
        COALESCE(m.bmi::double precision, s."BMI") AS bmi,
        COALESCE(m.stage::text, s."Stage"::text) AS stage,
        COALESCE(m."ID", s."MetaObjectID")::integer AS meta_object_id
      FROM portal."Samples" s
      LEFT JOIN "Meta"."VOmicsSample" m ON m."ID" = s."MetaObjectID"
    ) r
    WHERE (
        r.raw_customer_id IS NULL
        OR omics_clinical.fn_user_can_access_customer(p_user_id, r.raw_customer_id)
      )
      AND (v_patient_id IS NULL OR r.patient_id = v_patient_id)
      AND (v_customer_id IS NULL OR r.customer_id = v_customer_id)
      AND (v_disease_id IS NULL OR r.disease_id = v_disease_id)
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
  ELSE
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
      r.meta_object_id
    FROM (
      SELECT
        s."ID" AS sample_id,
        s."CustomerID" AS raw_customer_id,
        omics_clinical.fn_resolve_patient_meta_id(s."PatientID") AS patient_id,
        omics_clinical.fn_resolve_customer_meta_id(s."CustomerID") AS customer_id,
        omics_clinical.fn_resolve_disease_meta_id(s."DiseaseID") AS disease_id,
        s."SampleName"::text AS sample_name,
        s."Age"::numeric AS age,
        s."BMI" AS bmi,
        s."Stage"::text AS stage,
        s."MetaObjectID" AS meta_object_id
      FROM portal."Samples" s
    ) r
    WHERE (
        r.raw_customer_id IS NULL
        OR omics_clinical.fn_user_can_access_customer(p_user_id, r.raw_customer_id)
      )
      AND (v_patient_id IS NULL OR r.patient_id = v_patient_id)
      AND (v_customer_id IS NULL OR r.customer_id = v_customer_id)
      AND (v_disease_id IS NULL OR r.disease_id = v_disease_id)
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
  END IF;
END;
$$;

DROP FUNCTION IF EXISTS omics_clinical.fn_semantic_institution_list(integer, jsonb, integer);

CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_institution_list(
  p_user_id integer,
  p_params jsonb,
  p_limit integer
)
RETURNS TABLE (
  institution_id integer,
  name text,
  meta_object_id integer
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_lim integer;
BEGIN
  IF p_user_id IS NULL THEN
    RETURN;
  END IF;
  v_lim := GREATEST(0, COALESCE(p_limit, 500));
  IF omics_clinical.fn_meta_read_from_meta('institution') THEN
    RETURN QUERY
    SELECT
      COALESCE((m.legacy_institution_id)::integer, i."ID") AS institution_id,
      COALESCE(m.name::text, i."Name"::text) AS name,
      COALESCE(m."ID", i."MetaObjectID")::integer AS meta_object_id
    FROM portal."Institutions" i
    LEFT JOIN "Meta"."VOmicsInstitution" m ON m."ID" = i."MetaObjectID"
    ORDER BY COALESCE(m.name::text, i."Name"::text)
    LIMIT v_lim;
  ELSE
    RETURN QUERY
    SELECT
      i."ID" AS institution_id,
      i."Name"::text AS name,
      i."MetaObjectID" AS meta_object_id
    FROM portal."Institutions" i
    ORDER BY i."Name"::text
    LIMIT v_lim;
  END IF;
END;
$$;

DROP FUNCTION IF EXISTS omics_clinical.fn_semantic_lab_batch_list(integer, jsonb, integer);

CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_lab_batch_list(
  p_user_id integer,
  p_params jsonb,
  p_limit integer
)
RETURNS TABLE (
  lab_batch_id integer,
  name text,
  lab_id integer,
  meta_object_id integer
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
    SELECT r.lab_batch_id, r.name, r.lab_id, r.meta_object_id
    FROM (
      SELECT
        COALESCE(m.legacy_batch_id::integer, b."ID"::integer) AS lab_batch_id,
        COALESCE(m.name::text, b."Name"::text) AS name,
        COALESCE(m.lab_id::integer, b."LabID"::integer) AS lab_id,
        COALESCE(m."ID", b."MetaObjectID")::integer AS meta_object_id
      FROM portal."Batches" b
      LEFT JOIN "Meta"."VOmicsLabBatch" m ON m."ID" = b."MetaObjectID"
      WHERE (v_lab_id IS NULL OR COALESCE(m.lab_id::integer, b."LabID"::integer) = v_lab_id)
      UNION ALL
      SELECT
        COALESCE(v.legacy_batch_id::integer, v."ID"::integer) AS lab_batch_id,
        v.name::text AS name,
        v.lab_id::integer AS lab_id,
        v."ID"::integer AS meta_object_id
      FROM "Meta"."VOmicsLabBatch" v
      WHERE (v_lab_id IS NULL OR v.lab_id::integer = v_lab_id)
        AND NOT EXISTS (
          SELECT 1
          FROM portal."Batches" b2
          WHERE b2."MetaObjectID" = v."ID"
        )
    ) r
    ORDER BY r.lab_batch_id
    LIMIT v_lim;
    RETURN;
  END IF;

  RETURN QUERY
  SELECT
    b."ID"::integer AS lab_batch_id,
    b."Name"::text AS name,
    b."LabID"::integer AS lab_id,
    b."MetaObjectID"::integer AS meta_object_id
  FROM portal."Batches" b
  WHERE (v_lab_id IS NULL OR b."LabID" = v_lab_id)
  ORDER BY b."ID"
  LIMIT v_lim;
END;
$$;

REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_disease_list(integer, jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_customer_list(integer, jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_patient_list(integer, jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_sample_list(integer, jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_institution_list(integer, jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION omics_clinical.fn_semantic_lab_batch_list(integer, jsonb, integer) FROM PUBLIC;

DO $meta_key_grants$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'goliath_portal') THEN
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_disease_list(integer, jsonb, integer) TO goliath_portal;
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_customer_list(integer, jsonb, integer) TO goliath_portal;
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_patient_list(integer, jsonb, integer) TO goliath_portal;
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_sample_list(integer, jsonb, integer) TO goliath_portal;
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_institution_list(integer, jsonb, integer) TO goliath_portal;
    GRANT EXECUTE ON FUNCTION omics_clinical.fn_semantic_lab_batch_list(integer, jsonb, integer) TO goliath_portal;
  END IF;
END
$meta_key_grants$;

-- ---------------------------------------------------------------------------
-- 3. Recognize role = 'meta_key' as 'object_id' in fn_semantic_attribute_fields()
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.fn_semantic_attribute_fields()
RETURNS TABLE (
  entity text,
  attribute text,
  column_name text,
  owning_class text,
  field_id integer,
  field_type text,
  relation jsonb,
  status text
)
LANGUAGE sql
STABLE
SET search_path = pg_catalog, pg_temp
AS $$
  SELECT
    e.namespace || '.' || e.code,
    a.code,
    a.column_name,
    c."Name",
    f."ID",
    t.name,
    t.schema_json -> 'x-goliath-relation',
    CASE
      WHEN f."ID" IS NOT NULL THEN 'field'
      WHEN c."ID" IS NULL
        OR e.storage_relation IS DISTINCT FROM format('"Meta".%I', 'V' || coalesce(c."TableName", c."Name"))
        THEN 'external'
      WHEN a.column_name = 'ID' OR a.role = 'meta_key' THEN 'object_id'
      ELSE 'missing'
    END
  FROM portal.semantic_entity e
  JOIN portal.semantic_attribute a ON a.entity_id = e.id
  LEFT JOIN "Meta"."Classes" c ON c."ID" = e.meta_class_id
  LEFT JOIN "Meta"."Fields" f ON f."ClassID" = c."ID" AND f."Name" = a.column_name
  LEFT JOIN wf.data_type t ON t.id = f."TypeID"
  WHERE e.namespace = 'omics'
  ORDER BY e.code, a.id;
$$;

-- ---------------------------------------------------------------------------
-- 4. Upsert portal.semantic_attribute (role = 'meta_key') for already-seeded
--    legacy-keyed omics entities (idempotent, upsert-only, no deletes)
-- ---------------------------------------------------------------------------
DO $meta_key_attrs$
DECLARE
  v_entity_id integer;
  v_code text;
BEGIN
  IF to_regclass('portal.semantic_entity') IS NULL
     OR to_regprocedure('portal.sp_semantic_register_attribute(integer,text,text,text,text,text[],text)') IS NULL THEN
    RETURN;
  END IF;

  FOREACH v_code IN ARRAY ARRAY[
    'customer',
    'disease',
    'patient',
    'sample',
    'lab_batch',
    'institution'
  ]
  LOOP
    SELECT e.id INTO v_entity_id
    FROM portal.semantic_entity e
    WHERE e.namespace = 'omics' AND e.code = v_code
    LIMIT 1;

    IF v_entity_id IS NOT NULL THEN
      CALL portal.sp_semantic_register_attribute(
        v_entity_id,
        'meta_object_id',
        'meta_object_id',
        'integer',
        'meta_key',
        ARRAY[]::text[],
        'none'
      );
    END IF;
  END LOOP;
END
$meta_key_attrs$;
