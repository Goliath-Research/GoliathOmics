-- 23_omics_field_sensitivity_and_audit.sql
--
-- HIPAA Phase B: O21 (Patient Code label), O24 (Omics field sensitivity & read audit),
-- and O13 (G4 object IDs in semantic read audit).
--
-- Guardrails:
--   * Only updates omics/* Meta classes and fields, never platform/* rows.
--   * Marks clinical fields 'sensitive', NEVER 'restricted' (until GoliathApp G1
--     encrypts restricted fields on write paths).
--   * Idempotent: safe to re-run after domain schema apply or meta_classes seed.

SET client_min_messages = warning;

-- O21: Relabel omics/Patient.name description to "Patient Code — the institution-assigned code, never a person's name".
UPDATE "Meta"."Fields" f
SET "Description" = 'Patient Code — the institution-assigned code, never a person''s name'
FROM "Meta"."Classes" c
WHERE f."ClassID" = c."ID"
  AND c."Name" = 'omics/Patient'
  AND f."Name" = 'name'
  AND f."Description" IS DISTINCT FROM 'Patient Code — the institution-assigned code, never a person''s name';

-- O24: Classify Omics clinical fields as 'sensitive' (never 'restricted') and enable read audit.
DO $omics_o24$
DECLARE
  v_has_sensitivity boolean;
  v_has_audit_reads boolean;
BEGIN
  SELECT EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = 'Meta'
      AND table_name = 'Fields'
      AND column_name = 'Sensitivity'
  ) INTO v_has_sensitivity;

  IF v_has_sensitivity THEN
    UPDATE "Meta"."Fields" f
    SET "Sensitivity" = 'sensitive'
    FROM "Meta"."Classes" c
    WHERE f."ClassID" = c."ID"
      AND (
        (c."Name" = 'omics/Patient' AND f."Name" IN ('name', 'external_id', 'year_born', 'sex', 'race', 'ethnicity'))
        OR (c."Name" = 'omics/Sample' AND f."Name" IN ('sample_name', 'age', 'bmi', 'stage'))
      )
      AND COALESCE(f."Sensitivity", 'none') NOT IN ('sensitive', 'restricted');
  ELSE
    RAISE NOTICE 'Meta.Fields.Sensitivity column not present; skipping O24 field classification';
  END IF;

  SELECT EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = 'Meta'
      AND table_name = 'Classes'
      AND column_name = 'AuditReads'
  ) INTO v_has_audit_reads;

  IF v_has_audit_reads THEN
    UPDATE "Meta"."Classes"
    SET "AuditReads" = true
    WHERE "Name" IN ('omics/Patient', 'omics/Sample')
      AND "AuditReads" IS DISTINCT FROM true;
  ELSE
    RAISE NOTICE 'Meta.Classes.AuditReads column not present; skipping O24 read-audit enablement';
  END IF;
END
$omics_o24$;

-- O13 / GoliathApp G4: Bind audit_object_id_key on omics clinical semantic entities so
-- portal.sp_run_semantic_request records returned object IDs in portal.access_audit.object_ids.
DO $omics_o13$
DECLARE
  v_has_key_col boolean;
BEGIN
  SELECT EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = 'portal'
      AND table_name = 'semantic_entity'
      AND column_name = 'audit_object_id_key'
  ) INTO v_has_key_col;

  IF v_has_key_col THEN
    UPDATE portal.semantic_entity
    SET audit_object_id_key = 'patient_id'
    WHERE namespace = 'omics'
      AND code = 'patient'
      AND audit_object_id_key IS DISTINCT FROM 'patient_id';

    UPDATE portal.semantic_entity
    SET audit_object_id_key = 'sample_id'
    WHERE namespace = 'omics'
      AND code = 'sample'
      AND audit_object_id_key IS DISTINCT FROM 'sample_id';
  ELSE
    RAISE NOTICE 'portal.semantic_entity.audit_object_id_key column not present; skipping O13 binding';
  END IF;
END
$omics_o13$;
