-- 28_omics_egress_policy.sql
--
-- HIPAA Phase C: O9 — Worker outbound egress policy and append-only egress ledger.
--
-- Adds:
--   * Meta class omics/EgressPolicy (Mode enum enforce/report_only, allowed message kinds,
--     allowed fields per kind, code/path policy, identifier deny-patterns) with SQL method Check.
--   * Backing policy table omics_clinical.egress_policy with default strict policy seed.
--   * Read-only append-only ledger omics_clinical.egress_ledger (message_kind, payload_sha256,
--     decision, rule_hit — NEVER payload content), registered with GoliathApp H1 when installed.
--
-- All timestamps are UTC timestamptz (*_at_utc). Idempotent: safe to re-run after files 01-27.

SET client_min_messages = warning;

CREATE SCHEMA IF NOT EXISTS omics_clinical;

-- ---------------------------------------------------------------------------
-- 1. Meta class: omics/EgressPolicy
-- ---------------------------------------------------------------------------
DO $register_o9_class$
DECLARE
  v_parent_entity integer;
  v_cls integer;
BEGIN
  PERFORM set_config('goliath.meta_defer_view_refresh', 'on', true);
  SELECT c."ID" INTO v_parent_entity FROM "Meta"."Classes" c WHERE c."Name" = 'platform/Entity' LIMIT 1;

  IF v_parent_entity IS NOT NULL THEN
    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/EgressPolicy', v_parent_entity, 'OmicsEgressPolicy'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/EgressPolicy');
  END IF;

  SELECT c."ID" INTO v_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/EgressPolicy' LIMIT 1;
  IF v_cls IS NOT NULL THEN
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'policy_name', 'omics/meta/egress_policy_name', 'string',
      '{"type": "string", "maxLength": 64}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'mode', 'omics/meta/egress_mode', 'string',
      '{"type": "string", "enum": ["enforce", "report_only"]}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'allowed_message_kinds', 'omics/meta/egress_message_kinds', 'array',
      '{"type": "array", "items": {"type": "string", "enum": ["claim", "result", "fail_task", "heartbeat", "enrollment", "session_open", "wake_wait", "storage_audit", "storage_credentials", "storage_data_key", "workflow_create", "rollout_report", "deploy_report", "log_shipping"]}}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'code_pattern_kind', 'omics/meta/patient_code_pattern', 'string',
      '{"type": "string", "enum": ["prefix_base32", "prefix_alnum", "public_archive_accession", "institution_alnum"]}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'relative_paths_only', 'omics/meta/bool', 'bool',
      '{"type": "boolean"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'deny_identifier_patterns', 'omics/meta/egress_deny_patterns', 'array',
      '{"type": "array", "items": {"type": "string", "enum": ["personal_name", "ssn", "phone", "email", "full_date", "mrn_digit_run", "absolute_path", "non_uuid_object_key"]}}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'is_active', 'omics/meta/bool', 'bool',
      '{"type": "boolean"}'::jsonb, true
    );
  END IF;

  PERFORM set_config('goliath.meta_defer_view_refresh', 'off', true);
  IF v_parent_entity IS NOT NULL THEN
    PERFORM "Meta".sp_class_regenerate_views(v_parent_entity);
  END IF;
  PERFORM "Meta".sp_backfill_all_class_hierarchies();
END
$register_o9_class$;

-- ---------------------------------------------------------------------------
-- 2. Backing tables: egress_policy & append-only egress_ledger (NO content)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.egress_policy (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  policy_name varchar(64) NOT NULL UNIQUE,
  mode varchar(16) NOT NULL DEFAULT 'enforce' CHECK (mode IN ('enforce', 'report_only')),
  allowed_message_kinds text[] NOT NULL
    CHECK (
      cardinality(allowed_message_kinds) >= 1
      AND allowed_message_kinds <@ ARRAY[
        'claim', 'result', 'fail_task', 'heartbeat', 'enrollment',
        'session_open', 'wake_wait', 'storage_audit', 'storage_credentials', 'storage_data_key',
        'workflow_create', 'rollout_report', 'deploy_report', 'log_shipping'
      ]::text[]
    ),
  allowed_fields_by_kind jsonb NOT NULL DEFAULT '{}'::jsonb,
  code_pattern_kind varchar(32) NOT NULL DEFAULT 'institution_alnum'
    CHECK (code_pattern_kind IN ('prefix_base32', 'prefix_alnum', 'public_archive_accession', 'institution_alnum')),
  relative_paths_only boolean NOT NULL DEFAULT true,
  deny_identifier_patterns text[] NOT NULL
    DEFAULT ARRAY[
      'personal_name', 'ssn', 'phone', 'email', 'full_date',
      'mrn_digit_run', 'absolute_path', 'non_uuid_object_key'
    ]::text[],
  is_active boolean NOT NULL DEFAULT true,
  updated_at_utc timestamptz NOT NULL DEFAULT now()
);

-- Keep allowed_message_kinds constraint synchronized on existing databases.
DO $sync_egress_kinds_check$
BEGIN
  ALTER TABLE omics_clinical.egress_policy
    DROP CONSTRAINT IF EXISTS egress_policy_allowed_message_kinds_check;
  ALTER TABLE omics_clinical.egress_policy
    ADD CONSTRAINT egress_policy_allowed_message_kinds_check CHECK (
      cardinality(allowed_message_kinds) >= 1
      AND allowed_message_kinds <@ ARRAY[
        'claim', 'result', 'fail_task', 'heartbeat', 'enrollment',
        'session_open', 'wake_wait', 'storage_audit', 'storage_credentials', 'storage_data_key',
        'workflow_create', 'rollout_report', 'deploy_report', 'log_shipping'
      ]::text[]
    );
END
$sync_egress_kinds_check$;

INSERT INTO omics_clinical.egress_policy (
  policy_name, mode, allowed_message_kinds, allowed_fields_by_kind,
  code_pattern_kind, relative_paths_only, is_active
) VALUES (
  'default_worker_egress',
  'enforce',
  ARRAY[
    'claim', 'result', 'fail_task', 'heartbeat', 'enrollment',
    'session_open', 'wake_wait', 'storage_audit', 'storage_credentials', 'storage_data_key',
    'workflow_create', 'rollout_report', 'deploy_report', 'log_shipping'
  ]::text[],
  '{
    "claim": ["worker_id", "max_lease_seconds", "capability"],
    "result": ["worker_id", "result_code", "output_json"],
    "fail_task": ["worker_id", "error_code", "error_message"],
    "heartbeat": ["worker_id", "extend_seconds"],
    "enrollment": ["cluster_key", "external_worker_key", "capabilities", "arc_resource_id"],
    "session_open": [],
    "wake_wait": ["worker_id", "timeout_seconds", "program_id"],
    "storage_audit": ["worker_id", "storage_endpoint_name", "provider", "bucket_or_container", "object_key", "operation", "occurred_at_utc", "bytes_transferred", "node_execution_id", "workflow_instance_id", "object_version_id", "content_sha256", "outcome", "error_code", "correlation_id"],
    "storage_credentials": ["worker_id", "storage_endpoint_name", "node_execution_id"],
    "storage_data_key": ["worker_id", "storage_endpoint_name", "object_key", "node_execution_id", "subject_ref", "data_key_id"],
    "workflow_create": ["workflow_version_id", "context_json", "start"],
    "rollout_report": ["worker_id", "rollout_id", "release_tag", "release_version", "target", "status", "occurred_at_utc", "recorded_at_utc", "artifact_path", "code_path", "metrics"],
    "deploy_report": ["worker_id", "deploy_id", "release_tag", "release_version", "environment", "target", "status", "occurred_at_utc", "recorded_at_utc", "commit_sha", "code_path"],
    "log_shipping": ["worker_id", "component", "level", "event_code", "sample_code", "study_code", "occurred_at_utc", "recorded_at_utc", "relative_path", "code_path", "fields"]
  }'::jsonb,
  'institution_alnum',
  true,
  true
)
ON CONFLICT (policy_name) DO UPDATE SET
  allowed_message_kinds = EXCLUDED.allowed_message_kinds,
  allowed_fields_by_kind = EXCLUDED.allowed_fields_by_kind,
  updated_at_utc = now();

CREATE TABLE IF NOT EXISTS omics_clinical.egress_ledger (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  policy_id integer NULL REFERENCES omics_clinical.egress_policy (id) ON DELETE RESTRICT,
  message_kind varchar(32) NOT NULL,
  payload_sha256 text NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
  decision varchar(16) NOT NULL CHECK (decision IN ('allowed', 'blocked', 'reported_only')),
  rule_hit varchar(64) NULL,
  worker_id integer NULL,
  recorded_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_omics_egress_ledger_kind_time
  ON omics_clinical.egress_ledger (message_kind, recorded_at_utc DESC);

COMMENT ON TABLE omics_clinical.egress_ledger IS
  'Append-only O9 outbound egress ledger: message kind, payload SHA-256, decision, and rule hit only — never payload content.';

REVOKE ALL ON omics_clinical.egress_ledger FROM PUBLIC;

CREATE OR REPLACE FUNCTION omics_clinical.fn_egress_ledger_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  RAISE EXCEPTION 'omics_clinical.egress_ledger is append-only'
    USING ERRCODE = 'insufficient_privilege';
END;
$$;

DO $register_egress_ledger$
BEGIN
  IF to_regprocedure('portal.sp_ledger_register(text,regclass,text,text,text[])') IS NOT NULL THEN
    DROP TRIGGER IF EXISTS trg_egress_ledger_guard ON omics_clinical.egress_ledger;
    DROP TRIGGER IF EXISTS trg_egress_ledger_no_truncate ON omics_clinical.egress_ledger;
    PERFORM portal.sp_ledger_register(
      'omics_clinical.egress_ledger',
      'omics_clinical.egress_ledger'::regclass,
      'id',
      'GoliathOmics O9 worker outbound egress ledger (message kind, payload SHA-256, decision, rule hit only)'
    );
  ELSE
    CREATE OR REPLACE TRIGGER trg_egress_ledger_guard
      BEFORE UPDATE OR DELETE ON omics_clinical.egress_ledger
      FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_egress_ledger_guard();
    CREATE OR REPLACE TRIGGER trg_egress_ledger_no_truncate
      BEFORE TRUNCATE ON omics_clinical.egress_ledger
      FOR EACH STATEMENT EXECUTE FUNCTION omics_clinical.fn_egress_ledger_guard();
  END IF;
END
$register_egress_ledger$;

-- ---------------------------------------------------------------------------
-- 3. omics/EgressPolicy.Check (SQL implementation + ledger logging)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.fn_egress_scan_jsonb(
  p_val jsonb,
  p_key text DEFAULT NULL,
  p_relative_paths_only boolean DEFAULT true
)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
SET search_path = omics_clinical, pg_temp
AS $$
DECLARE
  v_type text;
  v_text text;
  v_k text;
  v_v jsonb;
  v_hit text;
  v_key_re constant text := '^[A-Z0-9][A-Z0-9_-]{1,31}/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.[a-z0-9][a-z0-9._-]{0,31}$';
BEGIN
  IF p_val IS NULL OR jsonb_typeof(p_val) = 'null' THEN
    RETURN NULL;
  END IF;

  v_type := jsonb_typeof(p_val);

  IF v_type = 'object' THEN
    FOR v_k, v_v IN SELECT key, value FROM jsonb_each(p_val)
    LOOP
      v_hit := omics_clinical.fn_egress_scan_jsonb(v_v, v_k, p_relative_paths_only);
      IF v_hit IS NOT NULL THEN
        RETURN v_hit;
      END IF;
    END LOOP;
    RETURN NULL;
  END IF;

  IF v_type = 'array' THEN
    FOR v_v IN SELECT value FROM jsonb_array_elements(p_val)
    LOOP
      v_hit := omics_clinical.fn_egress_scan_jsonb(v_v, p_key, p_relative_paths_only);
      IF v_hit IS NOT NULL THEN
        RETURN v_hit;
      END IF;
    END LOOP;
    RETURN NULL;
  END IF;

  IF v_type = 'string' THEN
    v_text := p_val #>> '{}';
    IF v_text = '' THEN
      RETURN NULL;
    END IF;

    -- Skip strict check for ISO UTC timestamps in *_at_utc fields
    IF p_key IS NOT NULL AND p_key LIKE '%_at_utc'
       AND v_text ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z$' THEN
      RETURN NULL;
    END IF;

    -- Skip Azure Resource Manager IDs on arc_resource_id
    IF p_key = 'arc_resource_id' AND v_text ~ '^/subscriptions/[A-Za-z0-9_-]+/' THEN
      RETURN NULL;
    END IF;

    -- Storage audit object_key must strictly be <study>/<uuid v4>.<kind>
    IF p_key = 'object_key' AND v_text !~ v_key_re THEN
      RETURN 'non_uuid_object_key';
    END IF;

    -- Absolute filesystem path check on path-like keys or strings
    IF p_relative_paths_only AND p_key IS NOT NULL AND (
      p_key ILIKE '%path%' OR p_key ILIKE '%dir%' OR p_key ILIKE '%file%'
    ) THEN
      IF v_text ~ '^(/|[A-Za-z]:\\)' OR v_text LIKE '%..%' THEN
        RETURN 'absolute_path';
      END IF;
    END IF;

    -- Direct identifier / PHI patterns
    IF v_text ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$' THEN
      RETURN 'email';
    END IF;
    IF v_text ~ '(^|[^0-9])[0-9]{3}-[0-9]{2}-[0-9]{4}([^0-9]|$)' OR v_text ~ '^[0-9]{9}$' THEN
      RETURN 'ssn';
    END IF;
    IF v_text ~ '^(\+?1[-.\s]?)?\(?[0-9]{3}\)?[-.\s][0-9]{3}[-.\s][0-9]{4}$' OR v_text ~ '^\+[0-9]{10,15}$' THEN
      RETURN 'phone';
    END IF;
    IF v_text ~ '(^|[^0-9])(19[0-9]{2}|20[0-9]{2})[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12][0-9]|3[01])([^0-9]|$)'
       OR v_text ~ '(^|[^0-9])(0?[1-9]|1[0-2])[-/.](0?[1-9]|[12][0-9]|3[01])[-/.](19[0-9]{2}|20[0-9]{2})([^0-9]|$)' THEN
      RETURN 'full_date';
    END IF;
    IF v_text ~* '^(mr|mrs|ms|miss|dr|prof)\.?\s+[A-Za-z]'
       OR v_text ~ '^[A-Za-z][A-Za-z''-]+,\s*[A-Za-z][A-Za-z''-]+'
       OR v_text ~ '^[A-Z][a-z''-]+(\s+[A-Z][a-z''-]+)+$' THEN
      RETURN 'personal_name';
    END IF;
    IF v_text ~* '^mrn[-_:\s]*[0-9]+$'
       OR (v_text ~ '[0-9]{6,}'
           AND v_text !~ '^[0-9a-f]{40,64}$'
           AND v_text !~ '^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}'
           AND v_text !~ '(^|[-_])(SRR|ERR|DRR|ERS|SRS|SAMN|SAMEA|SAMD|SAME|PRJEB|PRJNA|PRJDA|GSM|GSE|HG|NA)[0-9]+([-_]|$)') THEN
      RETURN 'mrn_digit_run';
    END IF;
  END IF;

  RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_egress_policy_check(
  p_message_kind text,
  p_payload jsonb,
  p_policy_name text DEFAULT 'default_worker_egress',
  p_worker_id integer DEFAULT NULL
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, pg_temp
AS $$
DECLARE
  v_pol record;
  v_sha text;
  v_hit text := NULL;
  v_allowed_fields jsonb;
  v_k text;
  v_decision text;
  v_ledger_id bigint;
BEGIN
  SELECT p.* INTO v_pol
  FROM omics_clinical.egress_policy p
  WHERE p.policy_name = COALESCE(NULLIF(btrim(p_policy_name), ''), 'default_worker_egress')
    AND p.is_active = true
  LIMIT 1;

  v_sha := encode(sha256(convert_to(COALESCE(p_payload, '{}'::jsonb)::text, 'UTF8')), 'hex');

  IF NOT FOUND THEN
    v_hit := 'policy_not_found';
  ELSIF NOT (p_message_kind = ANY(v_pol.allowed_message_kinds)) THEN
    v_hit := 'message_kind_not_allowed';
  ELSE
    v_allowed_fields := v_pol.allowed_fields_by_kind -> p_message_kind;
    IF p_payload IS NOT NULL AND jsonb_typeof(p_payload) = 'object'
       AND v_allowed_fields IS NOT NULL AND jsonb_typeof(v_allowed_fields) = 'array' THEN
      FOR v_k IN SELECT key FROM jsonb_each(p_payload)
      LOOP
        IF NOT EXISTS (
          SELECT 1 FROM jsonb_array_elements_text(v_allowed_fields) af WHERE af = v_k
        ) THEN
          v_hit := 'field_not_allowed';
          EXIT;
        END IF;
      END LOOP;
    END IF;

    IF v_hit IS NULL THEN
      v_hit := omics_clinical.fn_egress_scan_jsonb(p_payload, NULL, v_pol.relative_paths_only);
    END IF;
  END IF;

  IF v_hit IS NULL THEN
    v_decision := 'allowed';
  ELSIF v_pol.id IS NOT NULL AND v_pol.mode = 'report_only' THEN
    v_decision := 'reported_only';
  ELSE
    v_decision := 'blocked';
  END IF;

  INSERT INTO omics_clinical.egress_ledger (
    policy_id, message_kind, payload_sha256, decision, rule_hit, worker_id
  ) VALUES (
    v_pol.id,
    left(COALESCE(p_message_kind, 'unknown'), 32),
    v_sha,
    v_decision,
    v_hit,
    p_worker_id
  )
  RETURNING id INTO v_ledger_id;

  RETURN jsonb_build_object(
    'allowed', v_decision <> 'blocked',
    'decision', v_decision,
    'rule_hit', v_hit,
    'payload_sha256', v_sha,
    'ledger_id', v_ledger_id
  );
END;
$$;

DO $register_o9_method$
DECLARE
  v_cls integer;
BEGIN
  SELECT c."ID" INTO v_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/EgressPolicy' LIMIT 1;
  IF v_cls IS NOT NULL THEN
    INSERT INTO "Meta"."Methods" ("ClassID", "Name", "Description", "ImplKind", "ImplRef", "IsAbstract")
    VALUES (
      v_cls,
      'Check',
      'Check an outbound worker payload against EgressPolicy and write a content-free egress_ledger row (O9).',
      'sql',
      'omics_clinical.sp_egress_policy_check',
      false
    )
    ON CONFLICT ("ClassID", "Name") DO UPDATE SET
      "Description" = EXCLUDED."Description",
      "ImplKind" = EXCLUDED."ImplKind",
      "ImplRef" = EXCLUDED."ImplRef",
      "IsAbstract" = EXCLUDED."IsAbstract";
  END IF;
END
$register_o9_method$;
