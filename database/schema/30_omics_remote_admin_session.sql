-- 30_omics_remote_admin_session.sql
--
-- HIPAA Phase D: O17 — Least-privilege, logged remote administration for on-prem workers.
--
-- Adds:
--   * RBAC partner approver role: partner_site_admin (partner-side approval only; never Goliath operator).
--   * Meta class: omics/RemoteAdminSession (AuditReads = true) with typed fields:
--       site_id (relation to omics/Institution), operator_user_id, operator_account,
--       justification, scope (restart_service, read_service_logs, upgrade_release, diagnose),
--       approved_by_user_id, approved_by_account, approved_at_utc, starts_at_utc,
--       expires_at_utc, closed_at_utc, recording_reference, review_outcome,
--       reviewer_user_id, reviewed_at_utc, status.
--   * Meta methods (ImplKind = 'sql'):
--       Request   (RequiresStepUp = true, StepUpMaxAgeSeconds = 300)
--       Approve   (partner role only; requesting operator cannot self-approve)
--       Close
--       Review    (non-self post-session review)
--       ExpireDue (expires elapsed sessions; expired sessions cannot be resumed)
--   * Backing table omics_clinical.remote_admin_session (with DB invariants: no active session
--     without partner approval, no self-approval, no self-review, no partner storage read access,
--     and state-machine trigger preventing expired or closed sessions from being resumed).
--   * Append-only event ledger omics_clinical.remote_admin_session_event (M8).
--
-- Access policy: remote administration occurs only through the partner's own access path
-- with partner-issued named accounts and MFA, and with zero read access to partner storage.
--
-- All timestamps are UTC timestamptz (*_at_utc). Idempotent: safe to re-run after files 01-29.

SET client_min_messages = warning;

CREATE SCHEMA IF NOT EXISTS omics_clinical;

-- ---------------------------------------------------------------------------
-- 1. Partner approver role (partner_site_admin)
-- ---------------------------------------------------------------------------
INSERT INTO "RBAC"."Roles" ("Name", "BypassScope")
SELECT 'partner_site_admin', false
WHERE NOT EXISTS (SELECT 1 FROM "RBAC"."Roles" r WHERE r."Name" = 'partner_site_admin');

-- ---------------------------------------------------------------------------
-- 2. Meta class: omics/RemoteAdminSession + SQL methods
-- ---------------------------------------------------------------------------
DO $register_o17_class$
DECLARE
  v_parent_entity integer;
  v_cls integer;
BEGIN
  PERFORM set_config('goliath.meta_defer_view_refresh', 'on', true);
  SELECT c."ID" INTO v_parent_entity FROM "Meta"."Classes" c WHERE c."Name" = 'platform/Entity' LIMIT 1;

  IF v_parent_entity IS NOT NULL THEN
    INSERT INTO "Meta"."Classes" ("Name", "ParentID", "TableName")
    SELECT 'omics/RemoteAdminSession', v_parent_entity, 'OmicsRemoteAdminSession'
    WHERE NOT EXISTS (SELECT 1 FROM "Meta"."Classes" c WHERE c."Name" = 'omics/RemoteAdminSession');
  END IF;

  SELECT c."ID" INTO v_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/RemoteAdminSession' LIMIT 1;
  IF v_cls IS NOT NULL THEN
    UPDATE "Meta"."Classes"
    SET "AuditReads" = true
    WHERE "ID" = v_cls;

    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'site_id', 'omics/ref/institution', 'int',
      '{"type": "integer", "x-goliath-relation": {"entity": "omics.institution", "class": "omics/Institution", "key": "institution_id"}}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'operator_user_id', 'omics/meta/int', 'int',
      '{"type": "integer"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'operator_account', 'omics/meta/remote_admin_account', 'string',
      '{"type": "string", "minLength": 2, "maxLength": 128}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'justification', 'omics/meta/remote_admin_justification', 'string',
      '{"type": "string", "minLength": 20, "maxLength": 2000}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'scope', 'omics/meta/remote_admin_scope', 'string',
      '{"type": "string", "enum": ["restart_service", "read_service_logs", "upgrade_release", "diagnose"]}'::jsonb,
      true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'approved_by_user_id', 'omics/meta/int_nullable', 'int',
      '{"type": ["integer", "null"]}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'approved_by_account', 'omics/meta/remote_admin_account_nullable', 'string',
      '{"type": ["string", "null"], "maxLength": 128}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'approved_at_utc', 'omics/meta/datetime_nullable', 'datetime',
      '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'starts_at_utc', 'omics/meta/datetime_nullable', 'datetime',
      '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'expires_at_utc', 'omics/meta/datetime', 'datetime',
      '{"type": "string", "format": "date-time"}'::jsonb, true
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'closed_at_utc', 'omics/meta/datetime_nullable', 'datetime',
      '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'recording_reference', 'omics/meta/recording_reference', 'string',
      '{"type": ["string", "null"], "maxLength": 256}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'review_outcome', 'omics/meta/remote_admin_review_outcome', 'string',
      '{"type": ["string", "null"], "enum": ["approved", "flagged", "escalated", null]}'::jsonb,
      false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'reviewer_user_id', 'omics/meta/int_nullable', 'int',
      '{"type": ["integer", "null"]}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'reviewed_at_utc', 'omics/meta/datetime_nullable', 'datetime',
      '{"type": ["string", "null"], "format": "date-time"}'::jsonb, false
    );
    PERFORM omics_clinical.sp_meta_upsert_class_field(
      v_cls, 'status', 'omics/meta/remote_admin_status', 'string',
      '{"type": "string", "enum": ["REQUESTED", "ACTIVE", "CLOSED", "EXPIRED"]}'::jsonb,
      true
    );

    INSERT INTO "Meta"."Methods" (
      "ClassID", "Name", "Description", "ImplKind", "ImplRef",
      "IsAbstract", "RequiresStepUp", "StepUpMaxAgeSeconds"
    )
    SELECT v_cls, m.name, m.descr, 'sql', m.impl_ref, false, m.step_up, m.max_age
    FROM (VALUES
      (
        'Request',
        'Request a time-boxed remote-admin session on an on-prem partner worker (step-up required; partner approval required before activation)',
        'omics_clinical.sp_remote_admin_session_request',
        true,
        300
      ),
      (
        'Approve',
        'Partner-side approval activating a requested remote-admin session (partner role only; operator cannot self-approve)',
        'omics_clinical.sp_remote_admin_session_approve',
        false,
        NULL::integer
      ),
      (
        'Close',
        'Close an active or requested remote-admin session and record partner recording reference',
        'omics_clinical.sp_remote_admin_session_close',
        false,
        NULL::integer
      ),
      (
        'Review',
        'Mandatory post-session review by a partner or security reviewer (operator cannot self-review)',
        'omics_clinical.sp_remote_admin_session_review',
        false,
        NULL::integer
      ),
      (
        'ExpireDue',
        'Expire elapsed remote-admin sessions (expired sessions cannot be resumed)',
        'omics_clinical.sp_session_remote_admin_session_expire_due',
        false,
        NULL::integer
      )
    ) AS m(name, descr, impl_ref, step_up, max_age)
    WHERE NOT EXISTS (
      SELECT 1 FROM "Meta"."Methods" x WHERE x."ClassID" = v_cls AND x."Name" = m.name
    );

    UPDATE "Meta"."Methods"
    SET "RequiresStepUp" = true,
        "StepUpMaxAgeSeconds" = COALESCE("StepUpMaxAgeSeconds", 300),
        "ImplKind" = 'sql',
        "ImplRef" = 'omics_clinical.sp_remote_admin_session_request'
    WHERE "ClassID" = v_cls
      AND "Name" = 'Request';
  END IF;

  PERFORM set_config('goliath.meta_defer_view_refresh', 'off', true);
  IF v_parent_entity IS NOT NULL THEN
    PERFORM "Meta".sp_class_regenerate_views(v_parent_entity);
  END IF;
  PERFORM "Meta".sp_backfill_all_class_hierarchies();
END
$register_o17_class$;

-- ---------------------------------------------------------------------------
-- 3. Backing table & append-only event ledger (M8)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS omics_clinical.remote_admin_session (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  site_id integer NOT NULL REFERENCES portal."Institutions" ("ID") ON DELETE RESTRICT,
  scope_id integer NULL REFERENCES "RBAC"."Scopes" ("ScopeID") ON DELETE RESTRICT,
  operator_user_id integer NOT NULL REFERENCES "RBAC"."Users" ("ID") ON DELETE RESTRICT,
  operator_account varchar(128) NOT NULL,
  justification text NOT NULL,
  scope varchar(32) NOT NULL,
  access_path varchar(128) NOT NULL DEFAULT 'partner_vpn_mfa',
  partner_storage_read_allowed boolean NOT NULL DEFAULT false,
  requested_duration_seconds integer NOT NULL DEFAULT 3600,
  status varchar(24) NOT NULL DEFAULT 'REQUESTED',
  approved_by_user_id integer NULL REFERENCES "RBAC"."Users" ("ID") ON DELETE RESTRICT,
  approved_by_account varchar(128) NULL,
  approved_at_utc timestamptz NULL,
  starts_at_utc timestamptz NULL,
  expires_at_utc timestamptz NOT NULL,
  closed_at_utc timestamptz NULL,
  closed_by_user_id integer NULL REFERENCES "RBAC"."Users" ("ID") ON DELETE RESTRICT,
  recording_reference varchar(256) NULL,
  review_outcome varchar(32) NULL,
  reviewer_user_id integer NULL REFERENCES "RBAC"."Users" ("ID") ON DELETE RESTRICT,
  reviewed_at_utc timestamptz NULL,
  review_notes text NULL,
  meta_obj_id integer NULL,
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT "CK_omics_remote_admin_scope"
    CHECK (scope IN ('restart_service', 'read_service_logs', 'upgrade_release', 'diagnose')),
  CONSTRAINT "CK_omics_remote_admin_status"
    CHECK (status IN ('REQUESTED', 'ACTIVE', 'CLOSED', 'EXPIRED')),
  CONSTRAINT "CK_omics_remote_admin_justification_len"
    CHECK (char_length(btrim(justification)) >= 20),
  CONSTRAINT "CK_omics_remote_admin_named_account"
    CHECK (
      char_length(btrim(operator_account)) >= 2
      AND lower(btrim(operator_account)) NOT IN ('root', 'admin', 'ubuntu', 'ec2-user', 'goliath', 'worker', 'service')
    ),
  CONSTRAINT "CK_omics_remote_admin_no_storage_read"
    CHECK (partner_storage_read_allowed = false),
  CONSTRAINT "CK_omics_remote_admin_duration"
    CHECK (requested_duration_seconds > 0 AND requested_duration_seconds <= 14400),
  CONSTRAINT "CK_omics_remote_admin_no_self_approval"
    CHECK (approved_by_user_id IS NULL OR approved_by_user_id <> operator_user_id),
  CONSTRAINT "CK_omics_remote_admin_active_requires_approval"
    CHECK (
      status <> 'ACTIVE'
      OR (approved_by_user_id IS NOT NULL AND approved_at_utc IS NOT NULL AND starts_at_utc IS NOT NULL)
    ),
  CONSTRAINT "CK_omics_remote_admin_window"
    CHECK (starts_at_utc IS NULL OR expires_at_utc > starts_at_utc),
  CONSTRAINT "CK_omics_remote_admin_review_outcome"
    CHECK (review_outcome IS NULL OR review_outcome IN ('approved', 'flagged', 'escalated')),
  CONSTRAINT "CK_omics_remote_admin_no_self_review"
    CHECK (reviewer_user_id IS NULL OR reviewer_user_id <> operator_user_id)
);

CREATE INDEX IF NOT EXISTS ix_omics_remote_admin_site_status
  ON omics_clinical.remote_admin_session (site_id, status, expires_at_utc);
CREATE INDEX IF NOT EXISTS ix_omics_remote_admin_unreviewed
  ON omics_clinical.remote_admin_session (created_at_utc)
  WHERE reviewed_at_utc IS NULL;

COMMENT ON TABLE omics_clinical.remote_admin_session IS
  'HIPAA O17 partner-approved, time-boxed, logged remote-admin sessions for on-prem workers. Access occurs only through the partner access path with partner-issued named accounts and MFA, and with zero read access to partner storage.';

REVOKE ALL ON omics_clinical.remote_admin_session FROM PUBLIC;

-- Enforce terminal-state immutability: expired and closed sessions can never be resumed.
CREATE OR REPLACE FUNCTION omics_clinical.fn_remote_admin_session_state_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF OLD.status = 'EXPIRED' AND NEW.status <> 'EXPIRED' THEN
    RAISE EXCEPTION 'expired remote admin session cannot be resumed (id=%)', OLD.id
      USING ERRCODE = 'GS409';
  END IF;
  IF OLD.status = 'CLOSED' AND NEW.status <> 'CLOSED' THEN
    RAISE EXCEPTION 'closed remote admin session cannot be resumed (id=%)', OLD.id
      USING ERRCODE = 'GS409';
  END IF;
  IF OLD.status = 'REQUESTED' AND NEW.status = 'ACTIVE' THEN
    IF NEW.approved_by_user_id IS NULL OR NEW.approved_at_utc IS NULL OR NEW.starts_at_utc IS NULL THEN
      RAISE EXCEPTION 'remote admin session requires partner approval before activation (id=%)', OLD.id
        USING ERRCODE = 'GS403';
    END IF;
    IF NEW.approved_by_user_id = NEW.operator_user_id THEN
      RAISE EXCEPTION 'requesting operator cannot self-approve remote admin session (id=%)', OLD.id
        USING ERRCODE = 'GS403';
    END IF;
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_omics_remote_admin_session_state_guard ON omics_clinical.remote_admin_session;
CREATE TRIGGER trg_omics_remote_admin_session_state_guard
  BEFORE UPDATE ON omics_clinical.remote_admin_session
  FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_remote_admin_session_state_guard();

-- Append-only event ledger (M8)
CREATE TABLE IF NOT EXISTS omics_clinical.remote_admin_session_event (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  session_id integer NOT NULL REFERENCES omics_clinical.remote_admin_session (id) ON DELETE RESTRICT,
  event_kind varchar(24) NOT NULL CHECK (event_kind IN ('requested', 'approved', 'closed', 'reviewed', 'expired')),
  actor_user_id integer NULL,
  details_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  recorded_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_omics_remote_admin_event_session
  ON omics_clinical.remote_admin_session_event (session_id, recorded_at_utc DESC);

COMMENT ON TABLE omics_clinical.remote_admin_session_event IS
  'Append-only M8 audit ledger for omics/RemoteAdminSession lifecycle transitions (O17).';

REVOKE ALL ON omics_clinical.remote_admin_session_event FROM PUBLIC;

CREATE OR REPLACE FUNCTION omics_clinical.fn_remote_admin_event_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  RAISE EXCEPTION 'omics_clinical.remote_admin_session_event is append-only'
    USING ERRCODE = 'insufficient_privilege';
END;
$$;

DO $register_remote_admin_ledger$
BEGIN
  IF to_regprocedure('portal.sp_ledger_register(text,regclass,text,text,text[])') IS NOT NULL THEN
    DROP TRIGGER IF EXISTS trg_remote_admin_event_guard ON omics_clinical.remote_admin_session_event;
    DROP TRIGGER IF EXISTS trg_remote_admin_event_no_truncate ON omics_clinical.remote_admin_session_event;
    PERFORM portal.sp_ledger_register(
      'omics_clinical.remote_admin_session_event',
      'omics_clinical.remote_admin_session_event'::regclass,
      'id',
      'GoliathOmics O17 remote-admin session lifecycle ledger (M8)'
    );
  ELSE
    CREATE OR REPLACE TRIGGER trg_remote_admin_event_guard
      BEFORE UPDATE OR DELETE ON omics_clinical.remote_admin_session_event
      FOR EACH ROW EXECUTE FUNCTION omics_clinical.fn_remote_admin_event_guard();
    CREATE OR REPLACE TRIGGER trg_remote_admin_event_no_truncate
      BEFORE TRUNCATE ON omics_clinical.remote_admin_session_event
      FOR EACH STATEMENT EXECUTE FUNCTION omics_clinical.fn_remote_admin_event_guard();
  END IF;
END
$register_remote_admin_ledger$;

-- ---------------------------------------------------------------------------
-- 4. Helper functions
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.fn_user_has_partner_admin_role(
  p_user_id integer,
  p_scope_id integer
)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = "RBAC", pg_temp
AS $$
  SELECT EXISTS (
    SELECT 1
    FROM "RBAC"."UserRoleGrants" g
    JOIN "RBAC"."Roles" r ON r."ID" = g."RoleID"
    WHERE g."UserID" = p_user_id
      AND g."Active"
      AND g."RevokedAtUtc" IS NULL
      AND r."Name" IN ('partner_site_admin', 'partner_admin')
      AND (
        COALESCE(r."BypassScope", false)
        OR p_scope_id IS NULL
        OR g."ScopeID" = p_scope_id
      )
  );
$$;

CREATE OR REPLACE FUNCTION omics_clinical.fn_remote_admin_session_is_active(
  p_remote_session_id integer
)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = omics_clinical, pg_temp
AS $$
  SELECT EXISTS (
    SELECT 1
    FROM omics_clinical.remote_admin_session s
    WHERE s.id = p_remote_session_id
      AND s.status = 'ACTIVE'
      AND s.approved_by_user_id IS NOT NULL
      AND s.approved_at_utc IS NOT NULL
      AND s.starts_at_utc IS NOT NULL
      AND s.starts_at_utc <= now()
      AND s.expires_at_utc > now()
  );
$$;

-- ---------------------------------------------------------------------------
-- 5. SQL Methods: Request, Approve, Close, Review, ExpireDue
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION omics_clinical.sp_remote_admin_session_request(
  p_session_token text,
  p_site_id integer,
  p_operator_account text,
  p_justification text,
  p_scope text,
  p_duration_seconds integer DEFAULT 3600
)
RETURNS TABLE (
  session_id integer,
  status text,
  expires_at_utc timestamptz,
  meta_obj_id integer
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", "RBAC", cfg, pg_temp
SET "TimeZone" = 'UTC'
AS $$
#variable_conflict use_column
DECLARE
  v_ctx record;
  v_account text := btrim(COALESCE(p_operator_account, ''));
  v_just text := btrim(COALESCE(p_justification, ''));
  v_scope text := lower(btrim(COALESCE(p_scope, '')));
  v_dur integer := COALESCE(p_duration_seconds, 3600);
  v_now timestamptz := now();
  v_expires timestamptz;
  v_id integer;
  v_cls integer;
  v_obj_id integer;
BEGIN
  SELECT * INTO v_ctx FROM portal.fn_session_resolve(p_session_token) LIMIT 1;
  IF v_ctx.session_id IS NULL OR COALESCE(v_ctx.revoked, false) THEN
    PERFORM portal.fn_semantic_raise('GS401', 'session denied');
  END IF;

  -- Enforce GoliathApp step-up authentication (RequiresStepUp = true on Request method).
  PERFORM portal.sp_session_assert_method_step_up(p_session_token, 'omics/RemoteAdminSession', 'Request');

  IF p_site_id IS NULL OR NOT EXISTS (
    SELECT 1 FROM portal."Institutions" i WHERE i."ID" = p_site_id
  ) THEN
    PERFORM portal.fn_semantic_raise('GS404', 'partner site (institution) not found');
  END IF;

  IF char_length(v_account) < 2
     OR lower(v_account) IN ('root', 'admin', 'ubuntu', 'ec2-user', 'goliath', 'worker', 'service') THEN
    PERFORM portal.fn_semantic_raise('GS400', 'operator_account must be a partner-issued named account');
  END IF;

  IF char_length(v_just) < 20 THEN
    PERFORM portal.fn_semantic_raise('GS400', 'remote admin justification must be at least 20 characters');
  END IF;

  IF v_scope NOT IN ('restart_service', 'read_service_logs', 'upgrade_release', 'diagnose') THEN
    PERFORM portal.fn_semantic_raise('GS400', 'invalid remote admin scope');
  END IF;

  IF v_dur <= 0 OR v_dur > 14400 THEN
    PERFORM portal.fn_semantic_raise('GS400', 'remote admin duration must be between 1 and 14400 seconds');
  END IF;

  v_expires := v_now + make_interval(secs => v_dur);

  PERFORM set_config('goliath.actor_user_id', v_ctx.user_id::text, true);
  PERFORM set_config('goliath.actor_session_id', v_ctx.session_id::text, true);

  INSERT INTO omics_clinical.remote_admin_session (
    site_id, scope_id, operator_user_id, operator_account, justification, scope,
    requested_duration_seconds, status, expires_at_utc, partner_storage_read_allowed
  ) VALUES (
    p_site_id, v_ctx.active_scope_id, v_ctx.user_id, v_account, v_just, v_scope,
    v_dur, 'REQUESTED', v_expires, false
  )
  RETURNING id INTO v_id;

  SELECT c."ID" INTO v_cls FROM "Meta"."Classes" c WHERE c."Name" = 'omics/RemoteAdminSession' LIMIT 1;
  IF v_cls IS NOT NULL THEN
    v_obj_id := "Meta".sp_obj_insert(
      v_cls,
      jsonb_build_object(
        'site_id', p_site_id,
        'operator_user_id', v_ctx.user_id,
        'operator_account', v_account,
        'justification', v_just,
        'scope', v_scope,
        'expires_at_utc', to_char(v_expires, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'status', 'REQUESTED'
      )
    );
    IF v_ctx.active_scope_id IS NOT NULL THEN
      INSERT INTO portal."ScopedMetaObjects" ("ObjID", "ScopeID")
      VALUES (v_obj_id, v_ctx.active_scope_id)
      ON CONFLICT DO NOTHING;
    END IF;
    UPDATE omics_clinical.remote_admin_session
    SET meta_obj_id = v_obj_id
    WHERE id = v_id;
  END IF;

  INSERT INTO omics_clinical.remote_admin_session_event (
    session_id, event_kind, actor_user_id, details_json
  ) VALUES (
    v_id, 'requested', v_ctx.user_id,
    jsonb_build_object(
      'site_id', p_site_id,
      'scope', v_scope,
      'duration_seconds', v_dur,
      'expires_at_utc', to_char(v_expires, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
    )
  );

  RETURN QUERY SELECT v_id, 'REQUESTED'::text, v_expires, v_obj_id;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_remote_admin_session_approve(
  p_session_token text,
  p_remote_session_id integer,
  p_partner_account text DEFAULT NULL,
  p_recording_reference text DEFAULT NULL
)
RETURNS TABLE (
  session_id integer,
  status text,
  approved_at_utc timestamptz,
  starts_at_utc timestamptz,
  expires_at_utc timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", "RBAC", pg_temp
SET "TimeZone" = 'UTC'
AS $$
#variable_conflict use_column
DECLARE
  v_ctx record;
  v_rec omics_clinical.remote_admin_session%ROWTYPE;
  v_now timestamptz := now();
  v_expires timestamptz;
  v_partner_acct text := NULLIF(btrim(COALESCE(p_partner_account, '')), '');
  v_recording text := NULLIF(btrim(COALESCE(p_recording_reference, '')), '');
BEGIN
  SELECT * INTO v_ctx FROM portal.fn_session_resolve(p_session_token) LIMIT 1;
  IF v_ctx.session_id IS NULL OR COALESCE(v_ctx.revoked, false) THEN
    PERFORM portal.fn_semantic_raise('GS401', 'session denied');
  END IF;

  SELECT * INTO v_rec FROM omics_clinical.remote_admin_session s WHERE s.id = p_remote_session_id;
  IF NOT FOUND THEN
    PERFORM portal.fn_semantic_raise('GS404', 'remote admin session not found');
  END IF;

  IF NOT omics_clinical.fn_user_has_partner_admin_role(v_ctx.user_id, COALESCE(v_rec.scope_id, v_ctx.active_scope_id)) THEN
    PERFORM portal.fn_semantic_raise('GS403', 'partner role required to approve remote admin session');
  END IF;

  IF v_rec.operator_user_id = v_ctx.user_id THEN
    PERFORM portal.fn_semantic_raise('GS403', 'requesting operator cannot approve their own remote admin session');
  END IF;

  IF v_rec.status = 'EXPIRED' THEN
    PERFORM portal.fn_semantic_raise('GS409', 'expired remote admin session cannot be resumed');
  END IF;
  IF v_rec.status <> 'REQUESTED' THEN
    PERFORM portal.fn_semantic_raise('GS409', format('remote admin session is not awaiting approval (status=%s)', v_rec.status));
  END IF;
  IF v_rec.expires_at_utc <= v_now THEN
    PERFORM portal.fn_semantic_raise('GS409', 'remote admin session request has already expired');
  END IF;

  v_expires := v_now + make_interval(secs => v_rec.requested_duration_seconds);

  PERFORM set_config('goliath.actor_user_id', v_ctx.user_id::text, true);
  PERFORM set_config('goliath.actor_session_id', v_ctx.session_id::text, true);

  UPDATE omics_clinical.remote_admin_session
  SET status = 'ACTIVE',
      approved_by_user_id = v_ctx.user_id,
      approved_by_account = v_partner_acct,
      approved_at_utc = v_now,
      starts_at_utc = v_now,
      expires_at_utc = v_expires,
      recording_reference = COALESCE(v_recording, recording_reference)
  WHERE id = p_remote_session_id;

  IF v_rec.meta_obj_id IS NOT NULL THEN
    PERFORM "Meta".sp_obj_update(
      v_rec.meta_obj_id,
      "Meta".fn_merged_obj_document(v_rec.meta_obj_id) || jsonb_build_object(
        'status', 'ACTIVE',
        'approved_by_user_id', v_ctx.user_id,
        'approved_by_account', v_partner_acct,
        'approved_at_utc', to_char(v_now, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'starts_at_utc', to_char(v_now, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'expires_at_utc', to_char(v_expires, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'recording_reference', COALESCE(v_recording, v_rec.recording_reference)
      )
    );
  END IF;

  INSERT INTO omics_clinical.remote_admin_session_event (
    session_id, event_kind, actor_user_id, details_json
  ) VALUES (
    p_remote_session_id, 'approved', v_ctx.user_id,
    jsonb_build_object(
      'approved_by_account', v_partner_acct,
      'starts_at_utc', to_char(v_now, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
      'expires_at_utc', to_char(v_expires, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
    )
  );

  RETURN QUERY SELECT p_remote_session_id, 'ACTIVE'::text, v_now, v_now, v_expires;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_remote_admin_session_close(
  p_session_token text,
  p_remote_session_id integer,
  p_recording_reference text DEFAULT NULL
)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", "RBAC", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_ctx record;
  v_rec omics_clinical.remote_admin_session%ROWTYPE;
  v_now timestamptz := now();
  v_recording text := NULLIF(btrim(COALESCE(p_recording_reference, '')), '');
  v_is_partner boolean;
  v_is_sec_admin boolean;
BEGIN
  SELECT * INTO v_ctx FROM portal.fn_session_resolve(p_session_token) LIMIT 1;
  IF v_ctx.session_id IS NULL OR COALESCE(v_ctx.revoked, false) THEN
    PERFORM portal.fn_semantic_raise('GS401', 'session denied');
  END IF;

  SELECT * INTO v_rec FROM omics_clinical.remote_admin_session s WHERE s.id = p_remote_session_id;
  IF NOT FOUND THEN
    PERFORM portal.fn_semantic_raise('GS404', 'remote admin session not found');
  END IF;

  v_is_partner := omics_clinical.fn_user_has_partner_admin_role(v_ctx.user_id, COALESCE(v_rec.scope_id, v_ctx.active_scope_id));
  v_is_sec_admin := portal.fn_semantic_session_has_permission(v_ctx.user_id, 'platform.security.admin');
  IF NOT v_is_partner AND NOT v_is_sec_admin AND v_rec.operator_user_id IS DISTINCT FROM v_ctx.user_id THEN
    PERFORM portal.fn_semantic_raise('GS403', 'not authorized to close remote admin session');
  END IF;

  IF v_rec.status = 'CLOSED' THEN
    RETURN false;
  END IF;
  IF v_rec.status = 'EXPIRED' THEN
    PERFORM portal.fn_semantic_raise('GS409', 'expired remote admin session cannot be closed or resumed');
  END IF;

  PERFORM set_config('goliath.actor_user_id', v_ctx.user_id::text, true);
  PERFORM set_config('goliath.actor_session_id', v_ctx.session_id::text, true);

  UPDATE omics_clinical.remote_admin_session
  SET status = 'CLOSED',
      closed_at_utc = v_now,
      closed_by_user_id = v_ctx.user_id,
      recording_reference = COALESCE(v_recording, recording_reference)
  WHERE id = p_remote_session_id;

  IF v_rec.meta_obj_id IS NOT NULL THEN
    PERFORM "Meta".sp_obj_update(
      v_rec.meta_obj_id,
      "Meta".fn_merged_obj_document(v_rec.meta_obj_id) || jsonb_build_object(
        'status', 'CLOSED',
        'closed_at_utc', to_char(v_now, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'recording_reference', COALESCE(v_recording, v_rec.recording_reference)
      )
    );
  END IF;

  INSERT INTO omics_clinical.remote_admin_session_event (
    session_id, event_kind, actor_user_id, details_json
  ) VALUES (
    p_remote_session_id, 'closed', v_ctx.user_id,
    jsonb_build_object(
      'closed_at_utc', to_char(v_now, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
      'recording_reference', COALESCE(v_recording, v_rec.recording_reference)
    )
  );

  RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_remote_admin_session_review(
  p_session_token text,
  p_remote_session_id integer,
  p_review_outcome text,
  p_recording_reference text DEFAULT NULL,
  p_review_notes text DEFAULT NULL
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "Meta", "RBAC", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_ctx record;
  v_rec omics_clinical.remote_admin_session%ROWTYPE;
  v_outcome text := lower(btrim(COALESCE(p_review_outcome, '')));
  v_recording text := NULLIF(btrim(COALESCE(p_recording_reference, '')), '');
  v_notes text := NULLIF(btrim(COALESCE(p_review_notes, '')), '');
  v_now timestamptz := now();
  v_is_partner boolean;
  v_is_sec_admin boolean;
BEGIN
  SELECT * INTO v_ctx FROM portal.fn_session_resolve(p_session_token) LIMIT 1;
  IF v_ctx.session_id IS NULL OR COALESCE(v_ctx.revoked, false) THEN
    PERFORM portal.fn_semantic_raise('GS401', 'session denied');
  END IF;

  IF v_outcome NOT IN ('approved', 'flagged', 'escalated') THEN
    PERFORM portal.fn_semantic_raise('GS400', 'invalid review outcome');
  END IF;

  SELECT * INTO v_rec FROM omics_clinical.remote_admin_session s WHERE s.id = p_remote_session_id;
  IF NOT FOUND THEN
    PERFORM portal.fn_semantic_raise('GS404', 'remote admin session not found');
  END IF;

  v_is_partner := omics_clinical.fn_user_has_partner_admin_role(v_ctx.user_id, COALESCE(v_rec.scope_id, v_ctx.active_scope_id));
  v_is_sec_admin := portal.fn_semantic_session_has_permission(v_ctx.user_id, 'platform.security.admin');
  IF NOT v_is_partner AND NOT v_is_sec_admin THEN
    PERFORM portal.fn_semantic_raise('GS403', 'partner or security admin role required to review remote admin session');
  END IF;

  IF v_rec.operator_user_id = v_ctx.user_id THEN
    PERFORM portal.fn_semantic_raise('GS403', 'operator cannot review their own remote admin session');
  END IF;

  IF v_rec.status = 'REQUESTED' THEN
    PERFORM portal.fn_semantic_raise('GS409', 'cannot review an unapproved remote admin session');
  END IF;

  PERFORM set_config('goliath.actor_user_id', v_ctx.user_id::text, true);
  PERFORM set_config('goliath.actor_session_id', v_ctx.session_id::text, true);

  UPDATE omics_clinical.remote_admin_session
  SET review_outcome = v_outcome,
      reviewer_user_id = v_ctx.user_id,
      reviewed_at_utc = v_now,
      review_notes = v_notes,
      recording_reference = COALESCE(v_recording, recording_reference)
  WHERE id = p_remote_session_id;

  IF v_rec.meta_obj_id IS NOT NULL THEN
    PERFORM "Meta".sp_obj_update(
      v_rec.meta_obj_id,
      "Meta".fn_merged_obj_document(v_rec.meta_obj_id) || jsonb_build_object(
        'review_outcome', v_outcome,
        'reviewer_user_id', v_ctx.user_id,
        'reviewed_at_utc', to_char(v_now, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'recording_reference', COALESCE(v_recording, v_rec.recording_reference)
      )
    );
  END IF;

  INSERT INTO omics_clinical.remote_admin_session_event (
    session_id, event_kind, actor_user_id, details_json
  ) VALUES (
    p_remote_session_id, 'reviewed', v_ctx.user_id,
    jsonb_build_object(
      'review_outcome', v_outcome,
      'recording_reference', COALESCE(v_recording, v_rec.recording_reference)
    )
  );
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_remote_admin_session_expire_due()
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, "Meta", pg_temp
SET "TimeZone" = 'UTC'
AS $$
DECLARE
  v_rec record;
  v_now timestamptz := now();
  v_count integer := 0;
BEGIN
  FOR v_rec IN
    SELECT *
    FROM omics_clinical.remote_admin_session s
    WHERE s.status IN ('REQUESTED', 'ACTIVE')
      AND s.expires_at_utc <= v_now
  LOOP
    UPDATE omics_clinical.remote_admin_session
    SET status = 'EXPIRED'
    WHERE id = v_rec.id;

    IF v_rec.meta_obj_id IS NOT NULL THEN
      PERFORM "Meta".sp_obj_update(
        v_rec.meta_obj_id,
        "Meta".fn_merged_obj_document(v_rec.meta_obj_id) || jsonb_build_object('status', 'EXPIRED')
      );
    END IF;

    INSERT INTO omics_clinical.remote_admin_session_event (
      session_id, event_kind, actor_user_id, details_json
    ) VALUES (
      v_rec.id, 'expired', NULL,
      jsonb_build_object(
        'previous_status', v_rec.status,
        'expired_at_utc', to_char(v_now, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
      )
    );

    v_count := v_count + 1;
  END LOOP;

  RETURN v_count;
END;
$$;

CREATE OR REPLACE FUNCTION omics_clinical.sp_session_remote_admin_session_expire_due(
  p_session_token text
)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = omics_clinical, portal, "RBAC", pg_temp
AS $$
DECLARE
  v_ctx record;
  v_is_partner boolean;
  v_is_sec_admin boolean;
BEGIN
  SELECT * INTO v_ctx FROM portal.fn_session_resolve(p_session_token) LIMIT 1;
  IF v_ctx.session_id IS NULL OR COALESCE(v_ctx.revoked, false) THEN
    PERFORM portal.fn_semantic_raise('GS401', 'session denied');
  END IF;

  v_is_partner := omics_clinical.fn_user_has_partner_admin_role(v_ctx.user_id, v_ctx.active_scope_id);
  v_is_sec_admin := portal.fn_semantic_session_has_permission(v_ctx.user_id, 'platform.security.admin');
  IF NOT v_is_partner AND NOT v_is_sec_admin THEN
    PERFORM portal.fn_semantic_raise('GS403', 'partner or security admin role required to expire remote admin sessions');
  END IF;

  RETURN omics_clinical.sp_remote_admin_session_expire_due();
END;
$$;
