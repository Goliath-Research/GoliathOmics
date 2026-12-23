-- Defense-in-depth PostgreSQL Row-Level Security (RLS) for GoliathOmics clinical & PHI tables.
--
-- Non-owner roles see ZERO rows by default unless the current session sets the matching
-- scoping GUC (comma-separated integer IDs):
--   - goliath.rls_organization_ids  (portal."Customers")
--   - goliath.rls_institution_ids   (portal."Patients", portal."Samples")
--   - goliath.rls_study_ids         (omics_clinical.* study-scoped tables)
--
-- Table owners / SECURITY DEFINER stored procedures continue operating unaffected.
-- Tables are checked with to_regclass() so this script is safely idempotent across
-- partial or phased schema deployments.

CREATE SCHEMA IF NOT EXISTS omics_clinical;

CREATE OR REPLACE FUNCTION omics_clinical.fn_rls_id_in_guc(p_id bigint, p_guc text)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
  SELECT CASE
    WHEN p_id IS NULL THEN false
    WHEN NULLIF(btrim(COALESCE(current_setting(p_guc, true), '')), '') IS NULL THEN false
    ELSE p_id::text = ANY (string_to_array(replace(current_setting(p_guc, true), ' ', ''), ','))
  END;
$$;

REVOKE ALL ON FUNCTION omics_clinical.fn_rls_id_in_guc(bigint, text) FROM PUBLIC;

DO $$
DECLARE
  v_tbl text;
  v_col text;
  v_guc text;
  v_has_col boolean;
BEGIN
  FOR v_tbl, v_col, v_guc IN
    VALUES
      ('portal."Customers"', 'OrganizationID', 'goliath.rls_organization_ids'),
      ('portal."Patients"', 'InstitutionID', 'goliath.rls_institution_ids'),
      ('portal."Samples"', 'InstitutionID', 'goliath.rls_institution_ids'),
      ('omics_clinical.results_clinical_record', 'study_id', 'goliath.rls_study_ids'),
      ('omics_clinical.stored_object', 'study_id', 'goliath.rls_study_ids'),
      ('omics_clinical.record_history', 'study_id', 'goliath.rls_study_ids'),
      ('omics_clinical.consent_attestation', 'study_id', 'goliath.rls_study_ids'),
      ('omics_clinical.erasure_request', 'study_id', 'goliath.rls_study_ids')
  LOOP
    IF to_regclass(v_tbl) IS NULL THEN
      CONTINUE;
    END IF;

    EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', v_tbl);
    EXECUTE format('DROP POLICY IF EXISTS p_omics_rls_scope ON %s', v_tbl);

    SELECT EXISTS (
      SELECT 1
      FROM pg_attribute a
      WHERE a.attrelid = to_regclass(v_tbl)
        AND a.attname = v_col
        AND NOT a.attisdropped
    ) INTO v_has_col;

    IF v_has_col THEN
      EXECUTE format(
        'CREATE POLICY p_omics_rls_scope ON %s FOR ALL USING (omics_clinical.fn_rls_id_in_guc(%I::bigint, %L)) WITH CHECK (omics_clinical.fn_rls_id_in_guc(%I::bigint, %L))',
        v_tbl, v_col, v_guc, v_col, v_guc
      );
    ELSE
      -- Fail closed if the expected scoping column is absent on this table version.
      EXECUTE format(
        'CREATE POLICY p_omics_rls_scope ON %s FOR ALL USING (false) WITH CHECK (false)',
        v_tbl
      );
    END IF;
  END LOOP;
END $$;
