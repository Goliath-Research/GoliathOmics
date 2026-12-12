-- 29_omics_history_cleanup.sql
--
-- HIPAA Phase C: O11 — History clean-up (Meta mirror scrubbing of O10 tier-1-only columns
-- and Meta method registration for authorized test-history purge).
--
-- Note on GoliathApp G1 (field encryption for Sensitivity='restricted'):
--   Pinned GoliathApp ref 9d57a03 does NOT yet wire automatic encrypt-on-write / decrypt-on-read
--   for restricted Meta fields (its trigger only rejects plaintext). Therefore all Omics clinical
--   fields remain Sensitivity='sensitive' (Guardrail 10) until G1 lands in GoliathApp.
--
-- Idempotent: safe to re-run after files 01-28.

SET client_min_messages = warning;

-- O11: Keep Patients.YearBorn (O10 tier-1 only) out of Meta ObjValues / ObjValuesHistory on mirror/backfill.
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
  -- O10/O11: YearBorn is tier-1 only and is never mirrored into Tier 2 Meta ObjValues/ObjValuesHistory.
  v_payload := jsonb_build_object(
    'Label', v_validated_code,
    'legacy_patient_id', v_row."ID",
    'institution_id', v_row."InstitutionID",
    'name', v_validated_code,
    'sex', v_row."Sex",
    'year_born', NULL,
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

-- O10/O11: Helper to purge SampleImportRow RawJson/CanonicalJson/ErrorsJson/ConflictsJson after import completes.
CREATE OR REPLACE FUNCTION omics_clinical.sp_sample_import_purge_staging(
  p_batch_id integer
)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_count integer;
BEGIN
  UPDATE portal."SampleImportRow"
  SET "RawJson" = NULL,
      "CanonicalJson" = NULL,
      "ErrorsJson" = NULL,
      "ConflictsJson" = NULL
  WHERE "BatchID" = p_batch_id
    AND (
      "RawJson" IS NOT NULL
      OR "CanonicalJson" IS NOT NULL
      OR "ErrorsJson" IS NOT NULL
      OR "ConflictsJson" IS NOT NULL
    );
  GET DIAGNOSTICS v_count = ROW_COUNT;

  UPDATE portal."SampleImportBatch"
  SET "FileName" = NULL,
      "MappingJson" = NULL
  WHERE "ID" = p_batch_id
    AND ("FileName" IS NOT NULL OR "MappingJson" IS NOT NULL);

  RETURN v_count;
END;
$$;

-- Register O11 purge method on omics/ResultsIntake (ImplKind = 'sql').
DO $register_o11_methods$
DECLARE
  v_intake_cls integer;
BEGIN
  SELECT c."ID" INTO v_intake_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ResultsIntake' LIMIT 1;
  IF v_intake_cls IS NOT NULL THEN
    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    VALUES (
      v_intake_cls,
      'PurgeTier1TestHistory',
      'Authorized purge with tombstones of test record_history rows holding O10 tier-1-only columns (O11).',
      'sql',
      'omics_clinical.sp_record_history_purge_tier1',
      false
    )
    ON CONFLICT ("ClassID", "Name") DO UPDATE SET
      "Description" = EXCLUDED."Description",
      "ImplKind" = EXCLUDED."ImplKind",
      "ImplRef" = EXCLUDED."ImplRef",
      "IsAbstract" = EXCLUDED."IsAbstract";
  END IF;
END
$register_o11_methods$;
