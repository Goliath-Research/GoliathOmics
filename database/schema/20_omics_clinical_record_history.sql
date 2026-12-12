-- 20_omics_clinical_record_history.sql
--
-- History for every GoliathOmics clinical record: "history must exist, no gaps".
--
-- GoliathOmics clinical data lives in relational tables (portal."Patients", "Samples",
-- "Institutions", ... from 01_portal_clinical_schema.sql, and the omics_clinical.* support
-- tables). GoliathApp's Meta history (ObjValuesHistory) covers Meta objects only, so these
-- tables need their own history. This file:
--
--   * creates omics_clinical.record_history: one row per insert, update or delete, with the
--     row key, the before and after row documents (scrubbed of O10 tier-1-only columns per O11),
--     the acting portal user and session (goliath.actor_user_id / goliath.actor_session_id,
--     set by GoliathApp's session resolve when present), the database login role and the
--     transaction id;
--   * installs an AFTER trigger on every tracked table; updates that change nothing (after
--     O10 tier-1 scrubbing) are not recorded;
--   * on first install, records the rows that already exist as 'baseline' entries (scrubbed),
--     so the history is complete from that moment;
--   * makes record_history a GoliathApp ledger (append-only, hash-chained, verified by
--     portal.fn_ledger_verify_all) when GoliathApp's History H1 is installed
--     (portal.sp_ledger_register). Without H1 the table is still append-only through its own
--     guard; re-running this file after GoliathApp is updated registers the ledger and chains
--     the rows already recorded;
--   * provides the O11 authorized-purge path (sp_record_history_purge_tier1) with tombstones
--     for test history so portal.fn_ledger_verify_all() continues to return 0 rows.
--
-- Idempotent. Run after GoliathApp's apply_schema.sh and files 01-19.

CREATE SCHEMA IF NOT EXISTS omics_clinical;

CREATE TABLE IF NOT EXISTS omics_clinical.record_history (
  history_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  table_name text NOT NULL,
  row_key jsonb NOT NULL,
  op text NOT NULL CHECK (op IN ('baseline', 'insert', 'update', 'delete', 'purge')),
  before_doc jsonb NULL,
  after_doc jsonb NULL,
  actor_user_id integer NULL,
  actor_session_id integer NULL,
  db_role text NOT NULL DEFAULT session_user,
  record_txid bigint NOT NULL DEFAULT txid_current(),
  recorded_at_utc timestamptz NOT NULL DEFAULT now()
);

-- Upgrade existing record_history op CHECK constraint idempotently to allow 'purge' (O11).
DO $upgrade_op_check$
DECLARE
  v_conname text;
BEGIN
  FOR v_conname IN
    SELECT c.conname
    FROM pg_constraint c
    WHERE c.conrelid = 'omics_clinical.record_history'::regclass
      AND c.contype = 'c'
      AND pg_get_constraintdef(c.oid) LIKE '%baseline%'
      AND pg_get_constraintdef(c.oid) NOT LIKE '%purge%'
  LOOP
    EXECUTE format('ALTER TABLE omics_clinical.record_history DROP CONSTRAINT %I', v_conname);
  END LOOP;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint c
    WHERE c.conrelid = 'omics_clinical.record_history'::regclass
      AND c.contype = 'c'
      AND pg_get_constraintdef(c.oid) LIKE '%purge%'
  ) THEN
    ALTER TABLE omics_clinical.record_history
      ADD CONSTRAINT ck_omics_record_history_op
      CHECK (op IN ('baseline', 'insert', 'update', 'delete', 'purge'));
  END IF;
END
$upgrade_op_check$;

CREATE INDEX IF NOT EXISTS ix_omics_record_history_row
  ON omics_clinical.record_history (table_name, row_key);

COMMENT ON TABLE omics_clinical.record_history IS
  'Append-only history of GoliathOmics clinical records (insert/update/delete/purge with O10 tier-1 columns excluded).';

REVOKE ALL ON omics_clinical.record_history FROM PUBLIC;

-- Standalone tombstone table used only when GoliathApp H1 (portal.ledger_tombstone) is not installed.
CREATE TABLE IF NOT EXISTS omics_clinical.record_history_tombstone (
  history_id bigint PRIMARY KEY,
  table_name text NOT NULL,
  row_key jsonb NOT NULL,
  purge_reason text NOT NULL,
  purged_txid bigint NOT NULL DEFAULT txid_current(),
  purged_at_utc timestamptz NOT NULL DEFAULT now()
);

REVOKE ALL ON omics_clinical.record_history_tombstone FROM PUBLIC;

-- Integer from a transaction-local setting, NULL when unset or not an integer.
CREATE OR REPLACE FUNCTION omics_clinical.fn_setting_int(p_name text)
RETURNS integer
LANGUAGE sql
STABLE
SET search_path = pg_catalog, pg_temp
AS $$
  SELECT CASE WHEN v ~ '^[0-9]{1,9}$' THEN v::integer END
  FROM (SELECT current_setting(p_name, true) AS v) s;
$$;

-- O10/O11: Canonical map of table -> tier-1-only columns that must NEVER be copied into record_history.
CREATE OR REPLACE FUNCTION omics_clinical.fn_record_history_tier1_columns()
RETURNS TABLE (table_name text, excluded_columns text[])
LANGUAGE sql
IMMUTABLE
SET search_path = pg_catalog, pg_temp
AS $$
  VALUES
    ('portal.Patients'::text, ARRAY['YearBorn']::text[]),
    ('portal.Samples'::text, ARRAY['Height', 'Weight']::text[]),
    ('portal.SampleImportRow'::text, ARRAY['RawJson', 'CanonicalJson', 'ErrorsJson', 'ConflictsJson']::text[]),
    ('portal.SampleImportBatch'::text, ARRAY['FileName', 'MappingJson']::text[]);
$$;

-- O11: Strip O10 tier-1-only columns from a row JSON document before storing it in record_history.
CREATE OR REPLACE FUNCTION omics_clinical.fn_record_history_scrub_doc(
  p_table_name text,
  p_doc jsonb
)
RETURNS jsonb
LANGUAGE sql
IMMUTABLE
SET search_path = omics_clinical, pg_temp
AS $$
  SELECT CASE
    WHEN p_doc IS NULL THEN NULL
    ELSE COALESCE(
      (SELECT p_doc - t.excluded_columns
       FROM omics_clinical.fn_record_history_tier1_columns() t
       WHERE t.table_name = p_table_name
       LIMIT 1),
      p_doc
    )
  END;
$$;

-- O11: Audit helper listing any existing record_history rows that still carry O10 tier-1-only columns.
CREATE OR REPLACE FUNCTION omics_clinical.fn_record_history_find_tier1_rows(
  p_table_filter text DEFAULT NULL
)
RETURNS TABLE (history_id bigint, table_name text, found_columns text[])
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, pg_temp
AS $$
  SELECT
    h.history_id,
    h.table_name,
    ARRAY(
      SELECT DISTINCT col
      FROM unnest(t.excluded_columns) AS col
      WHERE (h.before_doc IS NOT NULL AND h.before_doc ? col)
         OR (h.after_doc IS NOT NULL AND h.after_doc ? col)
      ORDER BY col
    ) AS found_columns
  FROM omics_clinical.record_history h
  JOIN omics_clinical.fn_record_history_tier1_columns() t ON t.table_name = h.table_name
  WHERE (p_table_filter IS NULL OR h.table_name = p_table_filter)
    AND EXISTS (
      SELECT 1
      FROM unnest(t.excluded_columns) AS col
      WHERE (h.before_doc IS NOT NULL AND h.before_doc ? col)
         OR (h.after_doc IS NOT NULL AND h.after_doc ? col)
    )
  ORDER BY h.history_id;
$$;

-- AFTER ROW trigger. TG_ARGV lists the table's primary-key columns.
CREATE OR REPLACE FUNCTION omics_clinical.fn_record_history()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, pg_catalog, pg_temp
AS $$
DECLARE
  v_table text := TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME;
  v_old jsonb;
  v_new jsonb;
  v_src jsonb;
  v_key jsonb := '{}'::jsonb;
  v_col text;
BEGIN
  IF TG_OP IN ('UPDATE', 'DELETE') THEN
    v_old := omics_clinical.fn_record_history_scrub_doc(v_table, to_jsonb(OLD));
  END IF;
  IF TG_OP IN ('INSERT', 'UPDATE') THEN
    v_new := omics_clinical.fn_record_history_scrub_doc(v_table, to_jsonb(NEW));
  END IF;
  IF TG_OP = 'UPDATE' AND v_old = v_new THEN
    RETURN NULL;
  END IF;
  v_src := COALESCE(v_new, v_old);
  FOREACH v_col IN ARRAY TG_ARGV LOOP
    v_key := v_key || jsonb_build_object(v_col, v_src -> v_col);
  END LOOP;
  INSERT INTO omics_clinical.record_history (
    table_name, row_key, op, before_doc, after_doc, actor_user_id, actor_session_id
  )
  VALUES (
    v_table, v_key, lower(TG_OP), v_old, v_new,
    omics_clinical.fn_setting_int('goliath.actor_user_id'),
    omics_clinical.fn_setting_int('goliath.actor_session_id')
  );
  RETURN NULL;
END;
$$;

REVOKE ALL ON FUNCTION omics_clinical.fn_record_history() FROM PUBLIC;

-- Append-only guard used until GoliathApp's ledger takes over.
CREATE OR REPLACE FUNCTION omics_clinical.fn_record_history_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF TG_OP = 'DELETE' AND current_setting('omics.record_history_purge_authorized', true) = 'on' THEN
    RETURN OLD;
  END IF;
  RAISE EXCEPTION 'omics_clinical.record_history is append-only'
    USING ERRCODE = 'insufficient_privilege';
END;
$$;

-- O11: Authorized-purge path with tombstones for test history containing O10 tier-1-only columns.
-- Uses GoliathApp's portal.ledger_purge_authorization + portal.ledger_tombstone when H1 is installed
-- so portal.fn_ledger_verify_all() continues to return 0 rows.
CREATE OR REPLACE FUNCTION omics_clinical.sp_record_history_purge_tier1(
  p_reason text DEFAULT 'O11 tier-1 test history cleanup',
  p_actor_user_id integer DEFAULT NULL,
  p_table_filter text DEFAULT NULL
)
RETURNS TABLE (
  purged_count bigint,
  tombstone_count bigint,
  ledger_verified boolean
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_ids bigint[];
  v_purged bigint := 0;
  v_tombstones bigint := 0;
  v_verified boolean := true;
  v_has_h1 boolean;
  v_txid bigint;
  v_before_tombstones bigint := 0;
  v_after_tombstones bigint := 0;
BEGIN
  IF NULLIF(btrim(COALESCE(p_reason, '')), '') IS NULL THEN
    RAISE EXCEPTION 'purge reason is required' USING ERRCODE = 'GS400';
  END IF;

  SELECT COALESCE(array_agg(f.history_id ORDER BY f.history_id), ARRAY[]::bigint[])
  INTO v_ids
  FROM omics_clinical.fn_record_history_find_tier1_rows(p_table_filter) f;

  IF cardinality(v_ids) = 0 THEN
    IF to_regprocedure('portal.fn_ledger_verify_all()') IS NOT NULL THEN
      SELECT NOT EXISTS (SELECT 1 FROM portal.fn_ledger_verify_all()) INTO v_verified;
    END IF;
    purged_count := 0;
    tombstone_count := 0;
    ledger_verified := v_verified;
    RETURN NEXT;
    RETURN;
  END IF;

  v_has_h1 := (
    to_regclass('portal.ledger_purge_authorization') IS NOT NULL
    AND to_regclass('portal.ledger_tombstone') IS NOT NULL
    AND to_regprocedure('portal.fn_ledger_current_txid()') IS NOT NULL
    AND EXISTS (
      SELECT 1 FROM portal.ledger_registry r WHERE r.ledger_name = 'omics_clinical.record_history'
    )
  );

  IF v_has_h1 THEN
    v_txid := portal.fn_ledger_current_txid();

    SELECT count(*) INTO v_before_tombstones
    FROM portal.ledger_tombstone s
    WHERE s.ledger_name = 'omics_clinical.record_history';

    INSERT INTO portal.ledger_purge_authorization (txid, ledger_name, purge_id)
    VALUES (v_txid, 'omics_clinical.record_history', NULL)
    ON CONFLICT DO NOTHING;

    DELETE FROM omics_clinical.record_history h
    WHERE h.history_id = ANY(v_ids);
    GET DIAGNOSTICS v_purged = ROW_COUNT;

    DELETE FROM portal.ledger_purge_authorization a
    WHERE a.txid = v_txid
      AND a.ledger_name = 'omics_clinical.record_history';

    SELECT count(*) INTO v_after_tombstones
    FROM portal.ledger_tombstone s
    WHERE s.ledger_name = 'omics_clinical.record_history';
    v_tombstones := GREATEST(v_after_tombstones - v_before_tombstones, 0);

    INSERT INTO omics_clinical.record_history (
      table_name, row_key, op, before_doc, after_doc, actor_user_id, actor_session_id
    ) VALUES (
      'omics_clinical.record_history',
      jsonb_build_object('purge_txid', v_txid),
      'purge',
      NULL,
      jsonb_build_object(
        'purged_count', v_purged,
        'tombstone_count', v_tombstones,
        'table_filter', p_table_filter,
        'reason', btrim(p_reason)
      ),
      COALESCE(p_actor_user_id, omics_clinical.fn_setting_int('goliath.actor_user_id')),
      omics_clinical.fn_setting_int('goliath.actor_session_id')
    );

    IF to_regprocedure('portal.fn_ledger_verify_all()') IS NOT NULL THEN
      SELECT NOT EXISTS (SELECT 1 FROM portal.fn_ledger_verify_all()) INTO v_verified;
    END IF;
  ELSE
    INSERT INTO omics_clinical.record_history_tombstone (history_id, table_name, row_key, purge_reason)
    SELECT h.history_id, h.table_name, h.row_key, btrim(p_reason)
    FROM omics_clinical.record_history h
    WHERE h.history_id = ANY(v_ids)
    ON CONFLICT (history_id) DO NOTHING;
    GET DIAGNOSTICS v_tombstones = ROW_COUNT;

    PERFORM set_config('omics.record_history_purge_authorized', 'on', true);
    DELETE FROM omics_clinical.record_history h
    WHERE h.history_id = ANY(v_ids);
    GET DIAGNOSTICS v_purged = ROW_COUNT;
    PERFORM set_config('omics.record_history_purge_authorized', 'off', true);

    INSERT INTO omics_clinical.record_history (
      table_name, row_key, op, before_doc, after_doc, actor_user_id, actor_session_id
    ) VALUES (
      'omics_clinical.record_history',
      jsonb_build_object('purge_txid', txid_current()),
      'purge',
      NULL,
      jsonb_build_object(
        'purged_count', v_purged,
        'tombstone_count', v_tombstones,
        'table_filter', p_table_filter,
        'reason', btrim(p_reason)
      ),
      COALESCE(p_actor_user_id, omics_clinical.fn_setting_int('goliath.actor_user_id')),
      omics_clinical.fn_setting_int('goliath.actor_session_id')
    );
  END IF;

  purged_count := v_purged;
  tombstone_count := v_tombstones;
  ledger_verified := v_verified;
  RETURN NEXT;
END;
$$;

REVOKE EXECUTE ON FUNCTION omics_clinical.sp_record_history_purge_tier1(text, integer, text) FROM PUBLIC;

DO $install$
DECLARE
  v_tables text[] := ARRAY[
    'portal."Batches"', 'portal."CustomerInstitutions"', 'portal."Customers"',
    'portal."DiseaseDataSource"', 'portal."DiseaseFieldContract"', 'portal."Diseases"',
    'portal."Groups"', 'portal."GroupSamples"', 'portal."InstitutionLabs"',
    'portal."Institutions"', 'portal."Labs"', 'portal."LabSamples"', 'portal."Patients"',
    'portal."project"', 'portal."SampleImportBatch"', 'portal."SampleImportRow"',
    'portal."Samples"', 'portal."SamplesBreastCancer"', 'portal."SamplesProstateCancer"'
  ];
  v_name text;
  v_rel regclass;
  v_pk text[];
  v_args text;
  v_key_expr text;
  v_tbl_label text;
BEGIN
  -- Every omics_clinical table except the history/ledger/tombstone tables themselves.
  SELECT v_tables || COALESCE(array_agg(format('%I.%I', n.nspname, c.relname) ORDER BY c.relname), ARRAY[]::text[])
  INTO v_tables
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = 'omics_clinical'
    AND c.relkind IN ('r', 'p')
    AND c.relname NOT IN (
      'record_history',
      'record_history_tombstone',
      'results_intake_ledger',
      'gate_record',
      'egress_ledger'
    );

  FOREACH v_name IN ARRAY v_tables LOOP
    v_rel := to_regclass(v_name);
    CONTINUE WHEN v_rel IS NULL;

    SELECT array_agg(a.attname::text ORDER BY k.ord)
    INTO v_pk
    FROM pg_index i
    CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
    JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
    WHERE i.indrelid = v_rel AND i.indisprimary;
    IF v_pk IS NULL THEN
      RAISE EXCEPTION 'record history: % has no primary key', v_name;
    END IF;

    IF NOT EXISTS (
      SELECT 1 FROM pg_trigger WHERE tgrelid = v_rel AND tgname = 'trg_omics_record_history'
    ) THEN
      -- First install for this table: the rows that exist now are the baseline (scrubbed of O10 tier-1 columns).
      SELECT format('%s.%s', n.nspname, c.relname)
      INTO v_tbl_label
      FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.oid = v_rel;

      SELECT string_agg(format('%L, d -> %L', c, c), ', ') INTO v_key_expr FROM unnest(v_pk) AS c;
      EXECUTE format(
        'INSERT INTO omics_clinical.record_history (table_name, row_key, op, after_doc) '
        'SELECT %L, jsonb_build_object(%s), ''baseline'', omics_clinical.fn_record_history_scrub_doc(%L, d) '
        'FROM (SELECT to_jsonb(t) AS d FROM %s t) s ORDER BY 2',
        v_tbl_label, v_key_expr, v_tbl_label, v_rel
      );
      SELECT string_agg(quote_literal(c), ', ') INTO v_args FROM unnest(v_pk) AS c;
      EXECUTE format(
        'CREATE TRIGGER trg_omics_record_history AFTER INSERT OR UPDATE OR DELETE ON %s '
        'FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_record_history(%s)',
        v_rel, v_args
      );
    END IF;
  END LOOP;
END;
$install$;

DO $ledger$
BEGIN
  IF to_regprocedure('portal.sp_ledger_register(text,regclass,text,text,text[])') IS NOT NULL THEN
    -- GoliathApp History H1: hand append-only enforcement and the hash chain to the ledger.
    IF EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid = 'omics_clinical.record_history'::regclass
               AND tgname IN ('trg_omics_record_history_guard', 'trg_omics_record_history_no_truncate')) THEN
      DROP TRIGGER IF EXISTS trg_omics_record_history_guard ON omics_clinical.record_history;
      DROP TRIGGER IF EXISTS trg_omics_record_history_no_truncate ON omics_clinical.record_history;
    END IF;
    PERFORM portal.sp_ledger_register(
      'omics_clinical.record_history',
      'omics_clinical.record_history'::regclass,
      'history_id',
      'GoliathOmics clinical record history (insert/update/delete/purge with O10 tier-1 columns excluded)'
    );
  ELSE
    RAISE NOTICE 'GoliathApp History H1 (portal.sp_ledger_register) is not installed: omics_clinical.record_history is append-only but not hash-chained. Re-run this file after updating GoliathApp.';
    CREATE OR REPLACE TRIGGER trg_omics_record_history_guard
      BEFORE UPDATE OR DELETE ON omics_clinical.record_history
      FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_record_history_guard();
    CREATE OR REPLACE TRIGGER trg_omics_record_history_no_truncate
      BEFORE TRUNCATE ON omics_clinical.record_history
      FOR EACH STATEMENT EXECUTE FUNCTION omics_clinical.fn_record_history_guard();
  END IF;
END;
$ledger$;
