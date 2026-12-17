-- =============================================================================
-- GoliathOmics PR-F: Legacy Plaintext StoredObject Re-Encryption & Supersession
-- =============================================================================
-- Extends existing omics_clinical.stored_object / stored_object_event and
-- Meta class omics/StoredObject (no new platform/* classes) so legacy plaintext
-- FASTQ objects can be re-encrypted to GLTHENC1 under a new UUID key, verified,
-- and superseded with a full append-only ledger trail before gated deletion.
--
-- Safe to re-run (idempotent). All timestamps are UTC.
-- =============================================================================

ALTER TABLE omics_clinical.stored_object
  ADD COLUMN IF NOT EXISTS superseded_by_object_id bigint NULL
    REFERENCES omics_clinical.stored_object (id) ON DELETE RESTRICT,
  ADD COLUMN IF NOT EXISTS superseded_at_utc timestamptz NULL,
  ADD COLUMN IF NOT EXISTS key_provider_ref text NULL;

CREATE INDEX IF NOT EXISTS ix_omics_stored_object_superseded_by
  ON omics_clinical.stored_object (superseded_by_object_id)
  WHERE superseded_by_object_id IS NOT NULL;

DO $stored_object_reencryption_constraints$
DECLARE
  v_con record;
BEGIN
  -- Widen omics_clinical.stored_object.status CHECK to include 'SUPERSEDED'.
  FOR v_con IN
    SELECT c.conname
    FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    JOIN pg_namespace n ON n.oid = t.relnamespace
    WHERE n.nspname = 'omics_clinical'
      AND t.relname = 'stored_object'
      AND c.contype = 'c'
      AND pg_get_constraintdef(c.oid) LIKE '%CORRUPTED%'
      AND pg_get_constraintdef(c.oid) NOT LIKE '%SUPERSEDED%'
  LOOP
    EXECUTE format('ALTER TABLE omics_clinical.stored_object DROP CONSTRAINT %I', v_con.conname);
  END LOOP;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'chk_stored_object_status_v2'
      AND conrelid = 'omics_clinical.stored_object'::regclass
  ) THEN
    ALTER TABLE omics_clinical.stored_object
      ADD CONSTRAINT chk_stored_object_status_v2
      CHECK (status IN ('ACTIVE', 'VERIFIED', 'CORRUPTED', 'SUPERSEDED', 'DELETED'));
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'chk_stored_object_superseded_link'
      AND conrelid = 'omics_clinical.stored_object'::regclass
  ) THEN
    ALTER TABLE omics_clinical.stored_object
      ADD CONSTRAINT chk_stored_object_superseded_link
      CHECK (
        (status <> 'SUPERSEDED' OR (superseded_by_object_id IS NOT NULL AND superseded_at_utc IS NOT NULL))
        AND (superseded_by_object_id IS NULL OR superseded_by_object_id <> id)
      );
  END IF;

  -- Widen omics_clinical.stored_object_event.event_kind CHECK to include 'superseded'.
  FOR v_con IN
    SELECT c.conname
    FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    JOIN pg_namespace n ON n.oid = t.relnamespace
    WHERE n.nspname = 'omics_clinical'
      AND t.relname = 'stored_object_event'
      AND c.contype = 'c'
      AND pg_get_constraintdef(c.oid) LIKE '%verify_failed%'
      AND pg_get_constraintdef(c.oid) NOT LIKE '%superseded%'
  LOOP
    EXECUTE format('ALTER TABLE omics_clinical.stored_object_event DROP CONSTRAINT %I', v_con.conname);
  END LOOP;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'chk_stored_object_event_kind_v2'
      AND conrelid = 'omics_clinical.stored_object_event'::regclass
  ) THEN
    ALTER TABLE omics_clinical.stored_object_event
      ADD CONSTRAINT chk_stored_object_event_kind_v2
      CHECK (event_kind IN ('registered', 'verified_ok', 'verify_failed', 'superseded', 'deleted'));
  END IF;
END
$stored_object_reencryption_constraints$;

DO $register_stored_object_reencryption_meta$
DECLARE
  v_obj_cls integer;
BEGIN
  SELECT c."ID" INTO v_obj_cls
  FROM "Meta"."Classes" c
  WHERE c."Name" = 'omics/StoredObject'
  LIMIT 1;

  IF v_obj_cls IS NOT NULL THEN
    PERFORM set_config('goliath.meta_defer_view_refresh', 'on', true);

    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'superseded_by_object_id', 'omics/meta/bigint_nullable', 'int',
      '{"type": ["integer", "null"]}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'superseded_at_utc', 'omics/meta/timestamp_utc_nullable', 'string',
      '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_obj_cls, 'key_provider_ref', 'omics/meta/key_provider_ref', 'string',
      '{"type": ["string", "null"], "maxLength": 128}'::jsonb, false
    );

    PERFORM set_config('goliath.meta_defer_view_refresh', 'off', true);
    IF to_regprocedure('"Meta".sp_class_refresh_view(integer)') IS NOT NULL THEN
      PERFORM "Meta".sp_class_refresh_view(v_obj_cls);
    END IF;
  END IF;
END
$register_stored_object_reencryption_meta$;

-- Mark a legacy plaintext omics/StoredObject as SUPERSEDED by a newly registered,
-- verified GLTHENC1 encrypted replacement object, recording the transition in
-- Meta and the append-only stored_object_event ledger. Idempotent on re-run.
CREATE OR REPLACE FUNCTION omics_clinical.sp_stored_object_mark_superseded(
  p_legacy_object_id bigint,
  p_replacement_object_id bigint,
  p_key_provider_ref text DEFAULT NULL,
  p_actor_user_id integer DEFAULT NULL,
  p_superseded_at_utc timestamptz DEFAULT now()
)
RETURNS bigint
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_legacy record;
  v_repl record;
  v_now timestamptz := COALESCE(p_superseded_at_utc, now());
  v_kp text := NULLIF(btrim(COALESCE(p_key_provider_ref, '')), '');
BEGIN
  IF p_legacy_object_id = p_replacement_object_id THEN
    RAISE EXCEPTION 'cannot_supersede_object_with_itself: id=%', p_legacy_object_id
      USING ERRCODE = '22023';
  END IF;

  SELECT * INTO v_legacy
  FROM omics_clinical.stored_object
  WHERE id = p_legacy_object_id
  FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'legacy_stored_object_not_found: id=%', p_legacy_object_id
      USING ERRCODE = 'P0002';
  END IF;

  SELECT * INTO v_repl
  FROM omics_clinical.stored_object
  WHERE id = p_replacement_object_id
  FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'replacement_stored_object_not_found: id=%', p_replacement_object_id
      USING ERRCODE = 'P0002';
  END IF;

  IF v_repl.data_key_id IS NULL OR v_repl.ciphertext_sha256 IS NULL THEN
    RAISE EXCEPTION 'replacement_stored_object_not_encrypted: id=%', p_replacement_object_id
      USING ERRCODE = '23514';
  END IF;

  IF v_repl.status <> 'VERIFIED' THEN
    RAISE EXCEPTION 'replacement_stored_object_not_verified: id=% status=%', p_replacement_object_id, v_repl.status
      USING ERRCODE = '23514';
  END IF;

  IF v_repl.location_id <> v_legacy.location_id OR v_repl.subject_code <> v_legacy.subject_code THEN
    RAISE EXCEPTION 'replacement_stored_object_scope_mismatch: legacy=% replacement=%',
      p_legacy_object_id, p_replacement_object_id
      USING ERRCODE = '23514';
  END IF;

  IF v_repl.plaintext_sha256 <> v_legacy.plaintext_sha256 THEN
    RAISE EXCEPTION 'replacement_plaintext_sha256_mismatch: legacy=% replacement=%',
      p_legacy_object_id, p_replacement_object_id
      USING ERRCODE = '23514';
  END IF;

  -- Record key_provider_ref on the encrypted replacement if supplied.
  IF v_kp IS NOT NULL AND v_repl.key_provider_ref IS DISTINCT FROM v_kp THEN
    UPDATE omics_clinical.stored_object
    SET key_provider_ref = v_kp
    WHERE id = v_repl.id;

    IF v_repl.meta_obj_id IS NOT NULL THEN
      PERFORM "Meta".sp_obj_update(
        v_repl.meta_obj_id,
        "Meta".fn_merged_obj_document(v_repl.meta_obj_id) || jsonb_build_object(
          'key_provider_ref', v_kp
        )
      );
    END IF;
  END IF;

  -- Idempotent no-op if already superseded by this exact replacement.
  IF v_legacy.status = 'SUPERSEDED' AND v_legacy.superseded_by_object_id = v_repl.id THEN
    RETURN v_legacy.id;
  END IF;

  IF v_legacy.status = 'DELETED' THEN
    RAISE EXCEPTION 'legacy_stored_object_already_deleted: id=%', p_legacy_object_id
      USING ERRCODE = '22023';
  END IF;

  UPDATE omics_clinical.stored_object
  SET status = 'SUPERSEDED',
      superseded_by_object_id = v_repl.id,
      superseded_at_utc = v_now
  WHERE id = v_legacy.id;

  IF v_legacy.meta_obj_id IS NOT NULL THEN
    PERFORM "Meta".sp_obj_update(
      v_legacy.meta_obj_id,
      "Meta".fn_merged_obj_document(v_legacy.meta_obj_id) || jsonb_build_object(
        'status', 'SUPERSEDED',
        'superseded_by_object_id', v_repl.id,
        'superseded_at_utc', to_char(v_now, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
      )
    );
  END IF;

  INSERT INTO omics_clinical.stored_object_event (
    stored_object_id, event_kind, observed_plaintext_sha256,
    observed_ciphertext_sha256, observed_size_bytes, actor_user_id,
    reason_code, recorded_at_utc
  ) VALUES (
    v_legacy.id, 'superseded', v_legacy.plaintext_sha256,
    v_repl.ciphertext_sha256, v_legacy.size_bytes, p_actor_user_id,
    'reencrypted_glthenc1', v_now
  );

  RETURN v_legacy.id;
END;
$$;
