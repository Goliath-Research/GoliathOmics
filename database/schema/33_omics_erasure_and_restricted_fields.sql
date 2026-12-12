-- 33_omics_erasure_and_restricted_fields.sql
--
-- HIPAA Phase F:
--   * O11 (G1 completion): Promote O10 restricted Meta fields on omics/Patient
--         (external_id, year_born) to "Meta"."Fields"."Sensitivity" = 'restricted'
--         now that GoliathApp 88d788a G1 live write/read encryption is active, and
--         keep sp_meta_mirror_patient from writing plaintext into restricted fields
--         so "Meta"."ObjValues" and "Meta"."ObjValuesHistory" store ciphertext only.
--   * O19: Subject erasure and right-to-delete workflow compatible with append-only
--         history:
--         - Meta class omics/ErasureRequest (AuditReads = true, immutable / non-deletable
--           via DB triggers on both omics_clinical.erasure_request and "Meta"."Objs")
--         - ImplKind = 'sql' methods: Open, Execute (RequiresStepUp = true), Verify
--         - Legal-hold enforcement (S10 storage_retention_policy.legal_hold,
--           omics_clinical.subject_legal_hold, and platform/RetentionPolicy.LegalHold)
--         - Electronic signature preservation (21 CFR Part 11 / HIPAA: never deletes
--           platform/ElectronicSignature or "Meta"."ObjValuesHistory" rows)
--         - Authorized subject purge from omics_clinical.record_history preserving
--           portal.fn_ledger_verify_all() = 0
--         - Append-only M8 ledger omics_clinical.erasure_request_event
--
-- All timestamps are UTC timestamptz (*_at_utc).
-- Idempotent: safe to re-run after files 01-32.

SET client_min_messages = warning;

CREATE SCHEMA IF NOT EXISTS omics_clinical;

-- ---------------------------------------------------------------------------
-- 1. O11 G1 completion: mark O10 restricted Meta fields as 'restricted'
--    and prevent plaintext mirroring into restricted Meta fields.
-- ---------------------------------------------------------------------------
DO $o11_restricted_fields$
DECLARE
  v_has_sensitivity boolean;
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
    SET "Sensitivity" = 'restricted'
    FROM "Meta"."Classes" c
    WHERE f."ClassID" = c."ID"
      AND c."Name" = 'omics/Patient'
      AND f."Name" IN ('external_id', 'year_born')
      AND f."Sensitivity" IS DISTINCT FROM 'restricted';
  ELSE
    RAISE NOTICE 'Meta.Fields.Sensitivity column not present; skipping O11 restricted field promotion';
  END IF;
END
$o11_restricted_fields$;

-- O11 G1: Keep both year_born and external_id NULL during legacy SQL Meta mirroring so
-- plaintext never enters "Meta"."ObjValues" / "Meta"."ObjValuesHistory" (G1 encrypted writes
-- go through goliath_app.security.meta_fields.meta_obj_insert_encrypted / update_encrypted
-- with $goliath_enc=v1 AES-256-GCM envelopes).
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
  -- O10/O11 G1: year_born and external_id are Sensitivity='restricted'; legacy SQL mirror
  -- writes NULL so plaintext never enters Meta ObjValues/ObjValuesHistory.
  v_payload := jsonb_build_object(
    'Label', v_validated_code,
    'legacy_patient_id', v_row."ID",
    'institution_id', v_row."InstitutionID",
    'name', v_validated_code,
    'sex', v_row."Sex",
    'year_born', NULL,
    'race', v_row."Race",
    'ethnicity', v_row."Ethnicity",
    'external_id', NULL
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

-- ---------------------------------------------------------------------------
-- 2. O19 Meta class registration: omics/ErasureRequest
-- ---------------------------------------------------------------------------
DO $register_o19_erasure_class$
DECLARE
  v_entity_id integer;
  v_cls integer;
  v_has_audit_reads boolean;
BEGIN
  SELECT c."ID" INTO v_entity_id
  FROM "Meta"."Classes" c
  WHERE c."Name" = 'platform/Entity'
  LIMIT 1;
  IF v_entity_id IS NULL THEN
    RAISE NOTICE 'platform/Entity class not present; skipping omics/ErasureRequest registration';
    RETURN;
  END IF;

  PERFORM set_config('goliath.meta_defer_view_refresh', 'on', true);

  INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
  SELECT 'omics/ErasureRequest', v_entity_id, 'OmicsErasureRequest'
  WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ErasureRequest');

  SELECT c."ID" INTO v_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ErasureRequest' LIMIT 1;
  IF v_cls IS NOT NULL THEN
    SELECT EXISTS (
      SELECT 1 FROM information_schema.columns
      WHERE table_schema = 'Meta' AND table_name = 'Classes' AND column_name = 'AuditReads'
    ) INTO v_has_audit_reads;
    IF v_has_audit_reads THEN
      UPDATE "Meta"."Classes" SET "AuditReads" = true WHERE "ID" = v_cls;
    END IF;

    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'subject_code', 'omics/meta/subject_code', 'string',
      '{"type": "string", "maxLength": 64}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'study_id', 'omics/ref/study', 'int',
      '{"type": ["integer", "null"], "x-goliath-relation": {"entity": "omics.study", "class": "omics/Study", "key": "cfg_study_row_id"}}'::jsonb,
      false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'consent_attestation_id', 'omics/meta/int_nullable', 'int',
      '{"type": ["integer", "null"]}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'basis', 'omics/meta/erasure_basis', 'string',
      '{"type": "string", "enum": ["consent_withdrawal", "retention_expiry", "study_closure", "legal_order", "subject_request"]}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'requested_at_utc', 'omics/meta/datetime', 'datetime',
      '{"type": "string", "format": "date-time"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'executed_at_utc', 'omics/meta/datetime_nullable', 'datetime',
      '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'verified_at_utc', 'omics/meta/datetime_nullable', 'datetime',
      '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'status', 'omics/meta/erasure_status', 'string',
      '{"type": "string", "enum": ["open", "blocked_legal_hold", "executed", "verified", "rejected"]}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'deleted_results_rows', 'omics/meta/int', 'int',
      '{"type": "integer", "minimum": 0}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'purged_history_rows', 'omics/meta/int', 'int',
      '{"type": "integer", "minimum": 0}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'deleted_objects', 'omics/meta/int', 'int',
      '{"type": "integer", "minimum": 0}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'deferred_locked_objects', 'omics/meta/int', 'int',
      '{"type": "integer", "minimum": 0}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'shredded_subject_keys', 'omics/meta/int', 'int',
      '{"type": "integer", "minimum": 0}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'preserved_signature_count', 'omics/meta/int', 'int',
      '{"type": "integer", "minimum": 0}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'ledger_verify_failure_count', 'omics/meta/int_nullable', 'int',
      '{"type": ["integer", "null"], "minimum": 0}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'legal_hold_reason', 'omics/meta/legal_hold_reason', 'string',
      '{"type": ["string", "null"], "maxLength": 500}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'notes', 'omics/meta/erasure_notes', 'string',
      '{"type": ["string", "null"], "maxLength": 1000}'::jsonb, false
    );

    INSERT INTO "Meta"."Methods" (
      "ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract",
      "RequiresStepUp", "StepUpMaxAgeSeconds"
    )
    SELECT v_cls, m.name, m.descr, 'sql', m.impl_ref, false, m.req_step_up, m.step_up_age
    FROM (VALUES
      (
        'Open',
        'Open an immutable omics/ErasureRequest for a coded subject (HIPAA O19).',
        'omics_clinical.sp_erasure_request_open',
        false,
        NULL::integer
      ),
      (
        'Execute',
        'Execute subject erasure: check legal holds, preserve electronic signatures, delete results rows, invoke S10 ShredSubject, and purge subject record_history via authorized tombstone purge (HIPAA O19).',
        'omics_clinical.sp_erasure_request_execute',
        true,
        300
      ),
      (
        'Verify',
        'Verify subject erasure completion: zero active results/unlocked objects/active keys, shredded read state, and portal.fn_ledger_verify_all() = 0 (HIPAA O19).',
        'omics_clinical.sp_erasure_request_verify',
        false,
        NULL::integer
      )
    ) AS m(name, descr, impl_ref, req_step_up, step_up_age)
    WHERE NOT EXISTS (
      SELECT 1 FROM "Meta"."Methods" ex WHERE ex."ClassID" = v_cls AND ex."Name" = m.name
    );
  END IF;

  PERFORM set_config('goliath.meta_defer_view_refresh', 'off', true);
  PERFORM "Meta".sp_backfill_all_class_hierarchies();
END
$register_o19_erasure_class$;

-- ---------------------------------------------------------------------------
-- 3. Upgrade omics_clinical.erasure_request (created in 25_*) + immutability
-- ---------------------------------------------------------------------------
ALTER TABLE omics_clinical.erasure_request
  ALTER COLUMN study_id DROP NOT NULL;

ALTER TABLE omics_clinical.erasure_request
  ALTER COLUMN consent_attestation_id DROP NOT NULL;

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS basis varchar(32) NOT NULL DEFAULT 'consent_withdrawal';

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS executed_at_utc timestamptz NULL;

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS executed_by_user_id integer NULL;

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS verified_at_utc timestamptz NULL;

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS verified_by_user_id integer NULL;

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS deleted_results_rows integer NOT NULL DEFAULT 0;

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS purged_history_rows integer NOT NULL DEFAULT 0;

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS deleted_objects integer NOT NULL DEFAULT 0;

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS deferred_locked_objects integer NOT NULL DEFAULT 0;

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS shredded_subject_keys integer NOT NULL DEFAULT 0;

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS preserved_signature_count integer NOT NULL DEFAULT 0;

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS ledger_verify_failure_count integer NULL;

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS legal_hold_reason text NULL;

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS notes text NULL;

ALTER TABLE omics_clinical.erasure_request
  ADD COLUMN IF NOT EXISTS meta_obj_id integer NULL;

-- Replace legacy ON DELETE CASCADE FK and status CHECK constraint idempotently.
DO $upgrade_erasure_request_constraints$
DECLARE
  v_con record;
BEGIN
  -- Normalize any legacy status values if present.
  UPDATE omics_clinical.erasure_request SET status = 'open' WHERE status = 'in_progress';
  UPDATE omics_clinical.erasure_request SET status = 'executed' WHERE status = 'completed';

  -- Replace CASCADE FK on consent_attestation_id with RESTRICT so erasure requests cannot be cascade-deleted.
  FOR v_con IN
    SELECT c.conname
    FROM pg_constraint c
    WHERE c.conrelid = 'omics_clinical.erasure_request'::regclass
      AND c.contype = 'f'
      AND c.confdeltype = 'c'
  LOOP
    EXECUTE format('ALTER TABLE omics_clinical.erasure_request DROP CONSTRAINT %I', v_con.conname);
  END LOOP;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'omics_clinical.erasure_request'::regclass
      AND conname = 'fk_erasure_request_consent_attestation'
  ) THEN
    ALTER TABLE omics_clinical.erasure_request
      ADD CONSTRAINT fk_erasure_request_consent_attestation
      FOREIGN KEY (consent_attestation_id)
      REFERENCES omics_clinical.consent_attestation (id)
      ON DELETE RESTRICT;
  END IF;

  -- Replace legacy status CHECK constraint.
  FOR v_con IN
    SELECT c.conname
    FROM pg_constraint c
    WHERE c.conrelid = 'omics_clinical.erasure_request'::regclass
      AND c.contype = 'c'
      AND pg_get_constraintdef(c.oid) LIKE '%status%'
      AND c.conname <> 'ck_erasure_request_status_o19'
  LOOP
    EXECUTE format('ALTER TABLE omics_clinical.erasure_request DROP CONSTRAINT %I', v_con.conname);
  END LOOP;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'omics_clinical.erasure_request'::regclass
      AND conname = 'ck_erasure_request_status_o19'
  ) THEN
    ALTER TABLE omics_clinical.erasure_request
      ADD CONSTRAINT ck_erasure_request_status_o19
      CHECK (status IN ('open', 'blocked_legal_hold', 'executed', 'verified', 'rejected'));
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'omics_clinical.erasure_request'::regclass
      AND conname = 'ck_erasure_request_basis_o19'
  ) THEN
    ALTER TABLE omics_clinical.erasure_request
      ADD CONSTRAINT ck_erasure_request_basis_o19
      CHECK (basis IN (
        'consent_withdrawal',
        'retention_expiry',
        'study_closure',
        'legal_order',
        'subject_request'
      ));
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'omics_clinical.erasure_request'::regclass
      AND conname = 'ck_erasure_request_counts_nonneg'
  ) THEN
    ALTER TABLE omics_clinical.erasure_request
      ADD CONSTRAINT ck_erasure_request_counts_nonneg
      CHECK (
        deleted_results_rows >= 0
        AND purged_history_rows >= 0
        AND deleted_objects >= 0
        AND deferred_locked_objects >= 0
        AND shredded_subject_keys >= 0
        AND preserved_signature_count >= 0
        AND (ledger_verify_failure_count IS NULL OR ledger_verify_failure_count >= 0)
      );
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'omics_clinical.erasure_request'::regclass
      AND conname = 'ck_erasure_request_text_bounds'
  ) THEN
    ALTER TABLE omics_clinical.erasure_request
      ADD CONSTRAINT ck_erasure_request_text_bounds
      CHECK (
        (legal_hold_reason IS NULL OR length(legal_hold_reason) <= 500)
        AND (notes IS NULL OR length(notes) <= 1000)
      );
  END IF;
END
$upgrade_erasure_request_constraints$;

CREATE INDEX IF NOT EXISTS ix_omics_erasure_request_subject_status
  ON omics_clinical.erasure_request (subject_code, status);

CREATE INDEX IF NOT EXISTS ix_omics_erasure_request_requested_at
  ON omics_clinical.erasure_request (requested_at_utc DESC);

REVOKE ALL ON omics_clinical.erasure_request FROM PUBLIC;

-- Non-deletable trigger on omics_clinical.erasure_request (O19 acceptance: request cannot be deleted).
CREATE OR REPLACE FUNCTION omics_clinical.fn_erasure_request_no_delete()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = omics_clinical, pg_catalog, pg_temp
AS $$
BEGIN
  RAISE EXCEPTION 'erasure_request_delete_forbidden: omics/ErasureRequest rows cannot be deleted'
    USING ERRCODE = '42501';
END;
$$;

DROP TRIGGER IF EXISTS trg_erasure_request_no_delete ON omics_clinical.erasure_request;
CREATE TRIGGER trg_erasure_request_no_delete
  BEFORE DELETE ON omics_clinical.erasure_request
  FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_erasure_request_no_delete();

DROP TRIGGER IF EXISTS trg_erasure_request_no_truncate ON omics_clinical.erasure_request;
CREATE TRIGGER trg_erasure_request_no_truncate
  BEFORE TRUNCATE ON omics_clinical.erasure_request
  FOR EACH STATEMENT EXECUTE FUNCTION omics_clinical.fn_erasure_request_no_delete();

-- Also refuse DELETE on "Meta"."Objs" rows of class omics/ErasureRequest.
CREATE OR REPLACE FUNCTION omics_clinical.fn_meta_objs_erasure_request_no_delete()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = "Meta", omics_clinical, pg_catalog, pg_temp
AS $$
DECLARE
  v_erasure_cls integer;
BEGIN
  SELECT c."ID" INTO v_erasure_cls
  FROM "Meta"."Classes" c
  WHERE c."Name" = 'omics/ErasureRequest'
  LIMIT 1;
  IF v_erasure_cls IS NOT NULL AND OLD."ClassID" = v_erasure_cls THEN
    RAISE EXCEPTION 'erasure_request_meta_delete_forbidden: omics/ErasureRequest Meta objects cannot be deleted'
      USING ERRCODE = '42501';
  END IF;
  RETURN OLD;
END;
$$;

DROP TRIGGER IF EXISTS trg_meta_objs_erasure_request_no_delete ON "Meta"."Objs";
CREATE TRIGGER trg_meta_objs_erasure_request_no_delete
  BEFORE DELETE ON "Meta"."Objs"
  FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_meta_objs_erasure_request_no_delete();

-- ---------------------------------------------------------------------------
-- 4. O19 Study/Subject legal hold table & append-only M8 erasure_request_event ledger
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.subject_legal_hold (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  study_id integer NULL,
  subject_code varchar(64) NULL CHECK (subject_code IS NULL OR length(btrim(subject_code)) BETWEEN 1 AND 64),
  reason text NOT NULL CHECK (length(btrim(reason)) BETWEEN 1 AND 500),
  is_active boolean NOT NULL DEFAULT true,
  placed_by_user_id integer NULL,
  placed_at_utc timestamptz NOT NULL DEFAULT now(),
  released_by_user_id integer NULL,
  released_at_utc timestamptz NULL,
  CONSTRAINT ck_subject_legal_hold_target CHECK (study_id IS NOT NULL OR subject_code IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS ix_omics_subject_legal_hold_active
  ON omics_clinical.subject_legal_hold (is_active, subject_code, study_id);

REVOKE ALL ON omics_clinical.subject_legal_hold FROM PUBLIC;

CREATE OR REPLACE FUNCTION omics_clinical.sp_subject_legal_hold_set(
  p_subject_code text DEFAULT NULL,
  p_study_id integer DEFAULT NULL,
  p_reason text DEFAULT 'legal_hold',
  p_is_active boolean DEFAULT true,
  p_actor_user_id integer DEFAULT NULL
)
RETURNS bigint
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_sub text := NULLIF(btrim(COALESCE(p_subject_code, '')), '');
  v_reason text := NULLIF(btrim(COALESCE(p_reason, '')), '');
  v_id bigint;
BEGIN
  IF v_sub IS NULL AND p_study_id IS NULL THEN
    RAISE EXCEPTION 'legal_hold_target_required' USING ERRCODE = '22023';
  END IF;
  IF v_reason IS NULL THEN
    RAISE EXCEPTION 'legal_hold_reason_required' USING ERRCODE = '22023';
  END IF;

  IF p_is_active THEN
    INSERT INTO omics_clinical.subject_legal_hold (
      study_id, subject_code, reason, is_active, placed_by_user_id, placed_at_utc
    ) VALUES (
      p_study_id, v_sub, v_reason, true, p_actor_user_id, now()
    )
    RETURNING id INTO v_id;
  ELSE
    UPDATE omics_clinical.subject_legal_hold
    SET is_active = false,
        released_by_user_id = p_actor_user_id,
        released_at_utc = now()
    WHERE is_active = true
      AND (v_sub IS NULL OR subject_code = v_sub)
      AND (p_study_id IS NULL OR study_id = p_study_id)
    RETURNING id INTO v_id;
  END IF;

  RETURN COALESCE(v_id, 0);
END;
$$;

-- Append-only M8 event ledger for omics/ErasureRequest lifecycle transitions.
CREATE TABLE IF NOT EXISTS omics_clinical.erasure_request_event (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  erasure_request_id bigint NOT NULL REFERENCES omics_clinical.erasure_request (id) ON DELETE RESTRICT,
  event_kind varchar(32) NOT NULL
    CHECK (event_kind IN ('open', 'blocked_legal_hold', 'executed', 'verified', 'rejected')),
  subject_code_hash text NOT NULL CHECK (subject_code_hash ~ '^[0-9a-f]{64}$'),
  actor_user_id integer NULL,
  actor_session_id integer NULL,
  detail_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  recorded_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_omics_erasure_request_event_req
  ON omics_clinical.erasure_request_event (erasure_request_id, id);

REVOKE ALL ON omics_clinical.erasure_request_event FROM PUBLIC;

CREATE OR REPLACE FUNCTION omics_clinical.fn_erasure_request_event_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = omics_clinical, pg_catalog, pg_temp
AS $$
BEGIN
  RAISE EXCEPTION 'omics_clinical.erasure_request_event is append-only; % is not allowed', TG_OP
    USING ERRCODE = '42501';
END;
$$;

DO $register_erasure_event_ledger$
BEGIN
  IF to_regprocedure('portal.sp_ledger_register(text,regclass,text,text,text[])') IS NOT NULL THEN
    DROP TRIGGER IF EXISTS trg_erasure_request_event_no_mutate ON omics_clinical.erasure_request_event;
    DROP TRIGGER IF EXISTS trg_erasure_request_event_no_truncate ON omics_clinical.erasure_request_event;
    PERFORM portal.sp_ledger_register(
      'omics_clinical.erasure_request_event',
      'omics_clinical.erasure_request_event'::regclass,
      'id',
      'HIPAA O19 append-only erasure request lifecycle event ledger',
      ARRAY[
        'erasure_request_id',
        'event_kind',
        'subject_code_hash',
        'actor_user_id',
        'actor_session_id',
        'detail_json',
        'recorded_at_utc'
      ]
    );
  ELSE
    CREATE OR REPLACE TRIGGER trg_erasure_request_event_no_mutate
      BEFORE UPDATE OR DELETE ON omics_clinical.erasure_request_event
      FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_erasure_request_event_guard();
    CREATE OR REPLACE TRIGGER trg_erasure_request_event_no_truncate
      BEFORE TRUNCATE ON omics_clinical.erasure_request_event
      FOR EACH STATEMENT EXECUTE FUNCTION omics_clinical.fn_erasure_request_event_guard();
  END IF;
END
$register_erasure_event_ledger$;

-- ---------------------------------------------------------------------------
-- 5. O19 Authorized subject history purge & read-state helper
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.sp_record_history_purge_subject(
  p_subject_code text,
  p_reason text,
  p_actor_user_id integer DEFAULT NULL
)
RETURNS TABLE (
  purged_count bigint,
  tombstone_count bigint,
  ledger_verified boolean
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_catalog, pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_sub text := NULLIF(btrim(COALESCE(p_subject_code, '')), '');
  v_reason text := NULLIF(btrim(COALESCE(p_reason, '')), '');
  v_sub_hash text;
  v_patient_ids text[];
  v_target_ids bigint[];
  v_purged bigint := 0;
  v_tombstones bigint := 0;
  v_verified boolean := true;
  v_txid bigint;
  v_before_tombstones bigint := 0;
  v_after_tombstones bigint := 0;
BEGIN
  IF v_sub IS NULL THEN
    RAISE EXCEPTION 'subject_code is required' USING ERRCODE = '22023';
  END IF;
  IF v_reason IS NULL THEN
    RAISE EXCEPTION 'purge reason is required' USING ERRCODE = '22023';
  END IF;

  v_sub_hash := encode(sha256(convert_to(v_sub, 'UTF8')), 'hex');

  SELECT COALESCE(array_agg(p."ID"::text), ARRAY[]::text[])
  INTO v_patient_ids
  FROM portal."Patients" p
  WHERE p."Name" = v_sub;

  SELECT COALESCE(array_agg(h.history_id ORDER BY h.history_id), ARRAY[]::bigint[])
  INTO v_target_ids
  FROM omics_clinical.record_history h
  WHERE h.op <> 'purge'
    AND (
      (
        h.table_name = 'portal.Patients'
        AND (
          h.after_doc ->> 'Name' = v_sub
          OR h.before_doc ->> 'Name' = v_sub
          OR (cardinality(v_patient_ids) > 0 AND (h.row_key ->> 'ID') = ANY (v_patient_ids))
        )
      )
      OR (
        h.table_name = 'portal.Samples'
        AND cardinality(v_patient_ids) > 0
        AND (
          (h.after_doc ->> 'PatientID') = ANY (v_patient_ids)
          OR (h.before_doc ->> 'PatientID') = ANY (v_patient_ids)
        )
      )
      OR (
        h.table_name = 'omics_clinical.results_clinical_record'
        AND (
          h.after_doc ->> 'subject_code' = v_sub
          OR h.before_doc ->> 'subject_code' = v_sub
        )
      )
    );

  IF cardinality(v_target_ids) = 0 THEN
    IF to_regprocedure('portal.fn_ledger_verify_all()') IS NOT NULL THEN
      SELECT NOT EXISTS (SELECT 1 FROM portal.fn_ledger_verify_all()) INTO v_verified;
    END IF;
    purged_count := 0;
    tombstone_count := 0;
    ledger_verified := v_verified;
    RETURN NEXT;
    RETURN;
  END IF;

  IF to_regclass('portal.ledger_purge_authorization') IS NOT NULL
     AND to_regclass('portal.ledger_tombstone') IS NOT NULL
     AND to_regprocedure('portal.fn_ledger_current_txid()') IS NOT NULL
     AND EXISTS (
       SELECT 1 FROM portal.ledger_registry r WHERE r.ledger_name = 'omics_clinical.record_history'
     ) THEN
    v_txid := portal.fn_ledger_current_txid();

    SELECT count(*) INTO v_before_tombstones
    FROM portal.ledger_tombstone s
    WHERE s.ledger_name = 'omics_clinical.record_history';

    INSERT INTO portal.ledger_purge_authorization (txid, ledger_name, purge_id)
    VALUES (v_txid, 'omics_clinical.record_history', NULL)
    ON CONFLICT DO NOTHING;

    DELETE FROM omics_clinical.record_history h
    WHERE h.history_id = ANY (v_target_ids);
    GET DIAGNOSTICS v_purged = ROW_COUNT;

    DELETE FROM portal.ledger_purge_authorization a
    WHERE a.txid = v_txid
      AND a.ledger_name = 'omics_clinical.record_history';

    SELECT count(*) INTO v_after_tombstones
    FROM portal.ledger_tombstone s
    WHERE s.ledger_name = 'omics_clinical.record_history';
    v_tombstones := GREATEST(v_after_tombstones - v_before_tombstones, 0);

    INSERT INTO omics_clinical.record_history (
      table_name, row_key, op, before_doc, after_doc, actor_user_id
    ) VALUES (
      'omics_clinical.record_history',
      jsonb_build_object('purge_txid', v_txid, 'subject_code_hash', v_sub_hash),
      'purge',
      NULL,
      jsonb_build_object(
        'reason', v_reason,
        'subject_code_hash', v_sub_hash,
        'purged_count', v_purged,
        'tombstone_count', v_tombstones
      ),
      p_actor_user_id
    );

    IF to_regprocedure('portal.fn_ledger_verify_all()') IS NOT NULL THEN
      SELECT NOT EXISTS (SELECT 1 FROM portal.fn_ledger_verify_all()) INTO v_verified;
    END IF;
  ELSE
    INSERT INTO omics_clinical.record_history_tombstone (history_id, table_name, row_key, purge_reason)
    SELECT h.history_id, h.table_name, h.row_key, v_reason
    FROM omics_clinical.record_history h
    WHERE h.history_id = ANY (v_target_ids)
    ON CONFLICT (history_id) DO NOTHING;
    GET DIAGNOSTICS v_tombstones = ROW_COUNT;

    PERFORM set_config('omics.record_history_purge_authorized', 'on', true);
    DELETE FROM omics_clinical.record_history h
    WHERE h.history_id = ANY (v_target_ids);
    GET DIAGNOSTICS v_purged = ROW_COUNT;
    PERFORM set_config('omics.record_history_purge_authorized', 'off', true);

    INSERT INTO omics_clinical.record_history (
      table_name, row_key, op, before_doc, after_doc, actor_user_id
    ) VALUES (
      'omics_clinical.record_history',
      jsonb_build_object('purge_txid', txid_current(), 'subject_code_hash', v_sub_hash),
      'purge',
      NULL,
      jsonb_build_object(
        'reason', v_reason,
        'subject_code_hash', v_sub_hash,
        'purged_count', v_purged,
        'tombstone_count', v_tombstones
      ),
      p_actor_user_id
    );
  END IF;

  purged_count := v_purged;
  tombstone_count := v_tombstones;
  ledger_verified := v_verified;
  RETURN NEXT;
END;
$$;

REVOKE EXECUTE ON FUNCTION omics_clinical.sp_record_history_purge_subject(text, text, integer) FROM PUBLIC;

-- Read-state helper: returns 'shredded' once a subject has been erased or shredded in portal.shred_ledger.
CREATE OR REPLACE FUNCTION omics_clinical.fn_subject_erasure_read_state(p_subject_code text)
RETURNS text
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_catalog, pg_temp
AS $$
DECLARE
  v_sub text := NULLIF(btrim(COALESCE(p_subject_code, '')), '');
  v_sub_hash text;
BEGIN
  IF v_sub IS NULL THEN
    RETURN 'active';
  END IF;
  v_sub_hash := encode(sha256(convert_to(v_sub, 'UTF8')), 'hex');

  IF EXISTS (
    SELECT 1
    FROM omics_clinical.erasure_request er
    WHERE er.subject_code = v_sub
      AND er.status IN ('executed', 'verified')
  ) THEN
    RETURN 'shredded';
  END IF;

  IF to_regclass('portal.shred_ledger') IS NOT NULL AND EXISTS (
    SELECT 1
    FROM portal.shred_ledger sl
    WHERE sl.subject_ref_hash = v_sub_hash
  ) THEN
    RETURN 'shredded';
  END IF;

  RETURN 'active';
END;
$$;

-- Helper to mirror an erasure_request row into its omics/ErasureRequest Meta object.
CREATE OR REPLACE FUNCTION omics_clinical.sp_meta_mirror_erasure_request(p_erasure_request_id bigint)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_cls integer;
  v_req omics_clinical.erasure_request%ROWTYPE;
  v_payload jsonb;
  v_obj_id integer;
BEGIN
  SELECT c."ID" INTO v_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/ErasureRequest' LIMIT 1;
  IF v_cls IS NULL THEN
    RETURN NULL;
  END IF;

  SELECT * INTO v_req FROM omics_clinical.erasure_request WHERE id = p_erasure_request_id;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;

  v_payload := jsonb_build_object(
    'subject_code', v_req.subject_code,
    'study_id', v_req.study_id,
    'consent_attestation_id', v_req.consent_attestation_id,
    'basis', v_req.basis,
    'requested_at_utc', to_char(v_req.requested_at_utc AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
    'executed_at_utc', CASE WHEN v_req.executed_at_utc IS NULL THEN NULL ELSE to_char(v_req.executed_at_utc AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') END,
    'verified_at_utc', CASE WHEN v_req.verified_at_utc IS NULL THEN NULL ELSE to_char(v_req.verified_at_utc AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') END,
    'status', v_req.status,
    'deleted_results_rows', v_req.deleted_results_rows,
    'purged_history_rows', v_req.purged_history_rows,
    'deleted_objects', v_req.deleted_objects,
    'deferred_locked_objects', v_req.deferred_locked_objects,
    'shredded_subject_keys', v_req.shredded_subject_keys,
    'preserved_signature_count', v_req.preserved_signature_count,
    'ledger_verify_failure_count', v_req.ledger_verify_failure_count,
    'legal_hold_reason', v_req.legal_hold_reason,
    'notes', v_req.notes
  );

  IF v_req.meta_obj_id IS NULL THEN
    v_obj_id := "Meta".sp_obj_insert(v_cls, v_payload);
    UPDATE omics_clinical.erasure_request SET meta_obj_id = v_obj_id WHERE id = v_req.id;
  ELSE
    PERFORM "Meta".sp_obj_update(v_req.meta_obj_id, v_payload);
    v_obj_id := v_req.meta_obj_id;
  END IF;

  RETURN v_obj_id;
END;
$$;

-- ---------------------------------------------------------------------------
-- 6. O19 SQL Meta methods: Open, Execute, Verify
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.sp_erasure_request_open(
  p_subject_code text,
  p_basis text DEFAULT 'subject_request',
  p_study_id integer DEFAULT NULL,
  p_consent_attestation_id integer DEFAULT NULL,
  p_actor_user_id integer DEFAULT NULL,
  p_notes text DEFAULT NULL
)
RETURNS bigint
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_sub text;
  v_basis text := lower(btrim(COALESCE(p_basis, '')));
  v_notes text := NULLIF(btrim(COALESCE(p_notes, '')), '');
  v_id bigint;
  v_sub_hash text;
BEGIN
  IF v_basis NOT IN ('consent_withdrawal', 'retention_expiry', 'study_closure', 'legal_order', 'subject_request') THEN
    PERFORM portal.fn_semantic_raise('GS400', format('invalid_erasure_basis: %s', COALESCE(p_basis, 'null')));
  END IF;

  v_sub := omics_clinical.fn_validate_identifier_code(p_subject_code, 'patient_code', NULL, p_actor_user_id);
  v_sub_hash := encode(sha256(convert_to(v_sub, 'UTF8')), 'hex');

  INSERT INTO omics_clinical.erasure_request (
    study_id,
    subject_code,
    consent_attestation_id,
    basis,
    requested_by_user_id,
    requested_at_utc,
    status,
    notes
  ) VALUES (
    p_study_id,
    v_sub,
    p_consent_attestation_id,
    v_basis,
    p_actor_user_id,
    now(),
    'open',
    v_notes
  )
  RETURNING id INTO v_id;

  PERFORM omics_clinical.sp_meta_mirror_erasure_request(v_id);

  INSERT INTO omics_clinical.erasure_request_event (
    erasure_request_id, event_kind, subject_code_hash, actor_user_id, detail_json
  ) VALUES (
    v_id,
    'open',
    v_sub_hash,
    p_actor_user_id,
    jsonb_build_object('basis', v_basis, 'study_id', p_study_id)
  );

  RETURN v_id;
END;
$$;

-- Wire O12 ConsentAttestation.Withdraw to open the full O19 omics/ErasureRequest.
CREATE OR REPLACE FUNCTION omics_clinical.sp_consent_attestation_withdraw(
  p_attestation_id integer,
  p_actor_user_id integer DEFAULT NULL
)
RETURNS bigint
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
SET "TimeZone" = 'UTC'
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

  v_erasure_id := omics_clinical.sp_erasure_request_open(
    v_subject_code,
    'consent_withdrawal',
    v_study_id,
    p_attestation_id,
    p_actor_user_id,
    'opened by ConsentAttestation.Withdraw'
  );

  RETURN v_erasure_id;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_erasure_request_execute(
  p_session_token text,
  p_erasure_request_id bigint,
  p_as_of_utc timestamptz DEFAULT now(),
  p_platform_policy_obj_id integer DEFAULT NULL
)
RETURNS TABLE (
  erasure_request_id bigint,
  status text,
  deleted_results_rows integer,
  purged_history_rows integer,
  deleted_objects integer,
  deferred_locked_objects integer,
  shredded_subject_keys integer,
  preserved_signature_count integer,
  executed_at_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", "RBAC", pg_temp
SET "TimeZone" = 'UTC'
AS $$
#variable_conflict use_column
DECLARE
  v_ctx record;
  v_req omics_clinical.erasure_request%ROWTYPE;
  v_now timestamptz := COALESCE(p_as_of_utc, now());
  v_sub_hash text;
  v_hold_reason text := NULL;
  v_platform_hold boolean := false;
  v_sig_count integer := 0;
  v_deleted_results integer := 0;
  v_shred record;
  v_purge record;
BEGIN
  SELECT * INTO v_ctx FROM portal.fn_session_security_admin_require(p_session_token, NULL) LIMIT 1;
  PERFORM portal.fn_session_assert_step_up(v_ctx.session_id, 300, true);

  PERFORM set_config('goliath.actor_user_id', v_ctx.user_id::text, true);
  PERFORM set_config('goliath.actor_session_id', v_ctx.session_id::text, true);

  SELECT * INTO v_req
  FROM omics_clinical.erasure_request
  WHERE id = p_erasure_request_id
  FOR UPDATE;

  IF NOT FOUND THEN
    PERFORM portal.fn_semantic_raise('GS404', format('erasure_request_not_found: %s', p_erasure_request_id));
  END IF;

  IF v_req.status IN ('verified', 'rejected') THEN
    PERFORM portal.fn_semantic_raise('GS409', format('erasure_request_terminal_status: %s', v_req.status));
  END IF;

  v_sub_hash := encode(sha256(convert_to(v_req.subject_code, 'UTF8')), 'hex');

  -- Check legal holds: (1) S10 storage_retention_policy.legal_hold
  SELECT COALESCE(NULLIF(btrim(p.legal_hold_reason), ''), format('storage_retention_policy:%s', p.policy_code))
  INTO v_hold_reason
  FROM omics_clinical.stored_object s
  JOIN omics_clinical.storage_retention_policy p
    ON p.location_id = s.location_id
   AND p.file_kind_code = s.file_kind_code
   AND p.status = 'ACTIVE'
  WHERE s.subject_code = v_req.subject_code
    AND s.status <> 'DELETED'
    AND p.legal_hold = true
  ORDER BY p.id
  LIMIT 1;

  -- Check legal holds: (2) active study/subject legal hold
  IF v_hold_reason IS NULL THEN
    SELECT h.reason
    INTO v_hold_reason
    FROM omics_clinical.subject_legal_hold h
    WHERE h.is_active = true
      AND (
        h.subject_code = v_req.subject_code
        OR (v_req.study_id IS NOT NULL AND h.study_id = v_req.study_id AND h.subject_code IS NULL)
      )
    ORDER BY h.id
    LIMIT 1;
  END IF;

  -- Check legal holds: (3) platform/RetentionPolicy.LegalHold if provided
  IF v_hold_reason IS NULL AND p_platform_policy_obj_id IS NOT NULL THEN
    SELECT COALESCE(("Meta".fn_merged_obj_document(o."ID") ->> 'LegalHold')::boolean, false)
    INTO v_platform_hold
    FROM "Meta"."Objs" o
    JOIN "Meta"."Classes" c ON c."ID" = o."ClassID"
    WHERE o."ID" = p_platform_policy_obj_id
      AND c."Name" = 'platform/RetentionPolicy';

    IF v_platform_hold THEN
      v_hold_reason := format('platform_retention_policy:%s', p_platform_policy_obj_id);
    END IF;
  END IF;

  -- If blocked by any legal hold, persist blocked_legal_hold status and refuse erasure.
  IF v_hold_reason IS NOT NULL THEN
    UPDATE omics_clinical.erasure_request
    SET status = 'blocked_legal_hold',
        legal_hold_reason = left(v_hold_reason, 500)
    WHERE id = v_req.id;

    PERFORM omics_clinical.sp_meta_mirror_erasure_request(v_req.id);

    INSERT INTO omics_clinical.erasure_request_event (
      erasure_request_id, event_kind, subject_code_hash, actor_user_id, actor_session_id, detail_json, recorded_at_utc
    ) VALUES (
      v_req.id,
      'blocked_legal_hold',
      v_sub_hash,
      v_ctx.user_id,
      v_ctx.session_id,
      jsonb_build_object('legal_hold_reason', left(v_hold_reason, 500)),
      v_now
    );

    PERFORM portal.fn_session_security_admin_audit(
      v_ctx.session_id,
      v_ctx.user_id,
      v_ctx.active_scope_id,
      'omics.erasure.blocked_legal_hold',
      jsonb_build_object(
        'erasure_request_id', v_req.id,
        'subject_code_hash', v_sub_hash,
        'legal_hold_reason', left(v_hold_reason, 500)
      )
    );

    RETURN QUERY
    SELECT v_req.id, 'blocked_legal_hold'::text, 0, 0, 0, 0, 0, 0, NULL::timestamptz;
    RETURN;
  END IF;

  -- Count electronic signatures referencing this subject's Patient/Sample Meta objects;
  -- preserve all signature records and Meta ObjValuesHistory (21 CFR Part 11 / HIPAA).
  IF to_regprocedure('portal.fn_signature_class_id()') IS NOT NULL THEN
    SELECT count(*)::integer INTO v_sig_count
    FROM "Meta"."ObjValues" v
    WHERE v."ClassID" = portal.fn_signature_class_id()
      AND v."Data" ->> 'TargetKind' = 'meta.object'
      AND (v."Data" ->> 'TargetKey') IN (
        SELECT p."MetaObjectID"::text
        FROM portal."Patients" p
        WHERE p."Name" = v_req.subject_code
          AND p."MetaObjectID" IS NOT NULL
        UNION
        SELECT s."MetaObjectID"::text
        FROM portal."Samples" s
        JOIN portal."Patients" p ON p."ID" = s."PatientID"
        WHERE p."Name" = v_req.subject_code
          AND s."MetaObjectID" IS NOT NULL
      );
  END IF;

  -- 1. Delete subject rows from subject-keyed results tables.
  DELETE FROM omics_clinical.results_clinical_record r
  WHERE r.subject_code = v_req.subject_code
    AND (v_req.study_id IS NULL OR r.study_id = v_req.study_id);
  GET DIAGNOSTICS v_deleted_results = ROW_COUNT;

  -- 2. Invoke S10 ShredSubject (destroys subject data keys via portal.sp_session_shred_subject,
  --    deletes unlocked StoredObjects, and defers locked objects in stored_object_deferred_deletion).
  SELECT * INTO v_shred
  FROM omics_clinical.sp_storage_retention_shred_subject(
    p_session_token,
    v_req.subject_code,
    format('o19_erasure_request:%s:%s', v_req.id, v_req.basis),
    v_now,
    p_platform_policy_obj_id
  );

  -- 3. Purge subject rows from omics_clinical.record_history through authorized tombstone purge.
  SELECT * INTO v_purge
  FROM omics_clinical.sp_record_history_purge_subject(
    v_req.subject_code,
    format('o19_erasure_request:%s:%s', v_req.id, v_req.basis),
    v_ctx.user_id
  );

  -- 4. Record executed_at_utc and counts, sync Meta object, append event ledger, and audit.
  UPDATE omics_clinical.erasure_request
  SET status = 'executed',
      executed_at_utc = v_now,
      executed_by_user_id = v_ctx.user_id,
      legal_hold_reason = NULL,
      deleted_results_rows = v_deleted_results,
      purged_history_rows = COALESCE(v_purge.purged_count, 0)::integer,
      deleted_objects = COALESCE(v_shred.deleted_object_count, 0),
      deferred_locked_objects = COALESCE(v_shred.deferred_locked_count, 0),
      shredded_subject_keys = COALESCE(v_shred.shredded_key_count, 0),
      preserved_signature_count = COALESCE(v_sig_count, 0)
  WHERE id = v_req.id;

  PERFORM omics_clinical.sp_meta_mirror_erasure_request(v_req.id);

  INSERT INTO omics_clinical.erasure_request_event (
    erasure_request_id, event_kind, subject_code_hash, actor_user_id, actor_session_id, detail_json, recorded_at_utc
  ) VALUES (
    v_req.id,
    'executed',
    v_sub_hash,
    v_ctx.user_id,
    v_ctx.session_id,
    jsonb_build_object(
      'deleted_results_rows', v_deleted_results,
      'purged_history_rows', COALESCE(v_purge.purged_count, 0),
      'deleted_objects', COALESCE(v_shred.deleted_object_count, 0),
      'deferred_locked_objects', COALESCE(v_shred.deferred_locked_count, 0),
      'shredded_subject_keys', COALESCE(v_shred.shredded_key_count, 0),
      'preserved_signature_count', COALESCE(v_sig_count, 0)
    ),
    v_now
  );

  PERFORM portal.fn_session_security_admin_audit(
    v_ctx.session_id,
    v_ctx.user_id,
    v_ctx.active_scope_id,
    'omics.erasure.execute',
    jsonb_build_object(
      'erasure_request_id', v_req.id,
      'subject_code_hash', v_sub_hash,
      'deleted_results_rows', v_deleted_results,
      'purged_history_rows', COALESCE(v_purge.purged_count, 0),
      'deleted_objects', COALESCE(v_shred.deleted_object_count, 0),
      'deferred_locked_objects', COALESCE(v_shred.deferred_locked_count, 0),
      'shredded_subject_keys', COALESCE(v_shred.shredded_key_count, 0),
      'preserved_signature_count', COALESCE(v_sig_count, 0)
    )
  );

  RETURN QUERY
  SELECT
    v_req.id,
    'executed'::text,
    v_deleted_results,
    COALESCE(v_purge.purged_count, 0)::integer,
    COALESCE(v_shred.deleted_object_count, 0),
    COALESCE(v_shred.deferred_locked_count, 0),
    COALESCE(v_shred.shredded_key_count, 0),
    COALESCE(v_sig_count, 0),
    v_now;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_erasure_request_verify(
  p_session_token text,
  p_erasure_request_id bigint,
  p_as_of_utc timestamptz DEFAULT now()
)
RETURNS TABLE (
  erasure_request_id bigint,
  status text,
  remaining_results_rows integer,
  remaining_unlocked_objects integer,
  remaining_active_keys integer,
  shred_ledger_entries integer,
  subject_read_state text,
  ledger_verify_failure_count integer,
  verified_at_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", "RBAC", pg_temp
SET "TimeZone" = 'UTC'
AS $$
#variable_conflict use_column
DECLARE
  v_ctx record;
  v_req omics_clinical.erasure_request%ROWTYPE;
  v_now timestamptz := COALESCE(p_as_of_utc, now());
  v_sub_hash text;
  v_rem_results integer := 0;
  v_rem_unlocked integer := 0;
  v_rem_keys integer := 0;
  v_shred_entries integer := 0;
  v_read_state text;
  v_ledger_failures integer := 0;
BEGIN
  SELECT * INTO v_ctx FROM portal.fn_session_security_admin_require(p_session_token, NULL) LIMIT 1;

  PERFORM set_config('goliath.actor_user_id', v_ctx.user_id::text, true);
  PERFORM set_config('goliath.actor_session_id', v_ctx.session_id::text, true);

  SELECT * INTO v_req
  FROM omics_clinical.erasure_request
  WHERE id = p_erasure_request_id
  FOR UPDATE;

  IF NOT FOUND THEN
    PERFORM portal.fn_semantic_raise('GS404', format('erasure_request_not_found: %s', p_erasure_request_id));
  END IF;

  IF v_req.status NOT IN ('executed', 'verified') THEN
    PERFORM portal.fn_semantic_raise(
      'GS409',
      format('erasure_request_not_executed: status=%s', v_req.status)
    );
  END IF;

  v_sub_hash := encode(sha256(convert_to(v_req.subject_code, 'UTF8')), 'hex');

  -- (a) Verify no active subject results rows or unlocked stored objects remain.
  SELECT count(*)::integer INTO v_rem_results
  FROM omics_clinical.results_clinical_record r
  WHERE r.subject_code = v_req.subject_code
    AND (v_req.study_id IS NULL OR r.study_id = v_req.study_id);

  SELECT count(*)::integer INTO v_rem_unlocked
  FROM omics_clinical.stored_object s
  WHERE s.subject_code = v_req.subject_code
    AND s.status <> 'DELETED'
    AND (s.locked_until_utc IS NULL OR s.locked_until_utc <= v_now);

  v_read_state := omics_clinical.fn_subject_erasure_read_state(v_req.subject_code);

  -- (b) Verify subject data keys are shredded in portal.data_key and portal.shred_ledger.
  SELECT count(*)::integer INTO v_rem_keys
  FROM portal.data_key dk
  WHERE dk.subject_ref = v_req.subject_code
    AND (dk.status <> 'DESTROYED' OR dk.wrapped_key_b64 IS NOT NULL);

  SELECT count(*)::integer INTO v_shred_entries
  FROM portal.shred_ledger sl
  WHERE sl.subject_ref_hash = v_sub_hash;

  -- (c) Verify portal.fn_ledger_verify_all() returns 0 failure rows.
  IF to_regprocedure('portal.fn_ledger_verify_all()') IS NOT NULL THEN
    SELECT count(*)::integer INTO v_ledger_failures
    FROM portal.fn_ledger_verify_all();
  END IF;

  IF v_rem_results > 0 OR v_rem_unlocked > 0 OR v_rem_keys > 0 OR v_ledger_failures > 0 OR v_read_state <> 'shredded' THEN
    PERFORM portal.fn_semantic_raise(
      'GS409',
      format(
        'erasure_verification_failed: results=%s unlocked_objects=%s active_keys=%s ledger_failures=%s read_state=%s',
        v_rem_results, v_rem_unlocked, v_rem_keys, v_ledger_failures, v_read_state
      )
    );
  END IF;

  -- (d) Mark status = 'verified' with verified_at_utc.
  UPDATE omics_clinical.erasure_request
  SET status = 'verified',
      verified_at_utc = v_now,
      verified_by_user_id = v_ctx.user_id,
      ledger_verify_failure_count = v_ledger_failures
  WHERE id = v_req.id;

  PERFORM omics_clinical.sp_meta_mirror_erasure_request(v_req.id);

  INSERT INTO omics_clinical.erasure_request_event (
    erasure_request_id, event_kind, subject_code_hash, actor_user_id, actor_session_id, detail_json, recorded_at_utc
  ) VALUES (
    v_req.id,
    'verified',
    v_sub_hash,
    v_ctx.user_id,
    v_ctx.session_id,
    jsonb_build_object(
      'shred_ledger_entries', v_shred_entries,
      'subject_read_state', v_read_state,
      'ledger_verify_failure_count', v_ledger_failures
    ),
    v_now
  );

  PERFORM portal.fn_session_security_admin_audit(
    v_ctx.session_id,
    v_ctx.user_id,
    v_ctx.active_scope_id,
    'omics.erasure.verify',
    jsonb_build_object(
      'erasure_request_id', v_req.id,
      'subject_code_hash', v_sub_hash,
      'shred_ledger_entries', v_shred_entries,
      'ledger_verify_failure_count', v_ledger_failures
    )
  );

  RETURN QUERY
  SELECT
    v_req.id,
    'verified'::text,
    v_rem_results,
    v_rem_unlocked,
    v_rem_keys,
    v_shred_entries,
    v_read_state,
    v_ledger_failures,
    v_now;
END;
$$;

REVOKE EXECUTE ON FUNCTION omics_clinical.sp_erasure_request_execute(text, bigint, timestamptz, integer) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION omics_clinical.sp_erasure_request_verify(text, bigint, timestamptz) FROM PUBLIC;
