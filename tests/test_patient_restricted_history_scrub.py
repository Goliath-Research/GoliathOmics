"""Tests for PR-B: scrubbing legacy plaintext Patient restricted fields from history tables,
fail-closed live-row precondition, dry-run vs apply, idempotency, no-value audit logging,
H1 ledger integrity, and recurrence prevention on future Patient updates.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from shutil import which
import subprocess
import sys
from typing import Any
import uuid

import psycopg
import pytest

from goliath_app.security.envelope import is_encrypted_envelope
from goliath_app.security.key_providers import LocalKeyProvider
from goliath_omics.security.history_scrub import (
    META_HISTORY_TABLE,
    RECORD_HISTORY_TABLE,
    REDACTED_HISTORY_MARKER,
    SCRUB_AUDIT_ACTION_CODE,
    scrub_patient_restricted_history,
)
from goliath_omics.security.migration import migrate_patient_restricted_fields
from goliath_omics.security.restricted_writes import write_patient_restricted_fields

REPO_ROOT = Path(__file__).resolve().parents[1]


def _safe_tag() -> str:
    return f"H{uuid.uuid4().hex[:3]}Z{uuid.uuid4().hex[:3]}".upper()


def _sql_lit(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _make_local_key_provider(path: Path) -> LocalKeyProvider:
    kek = base64.b64encode(os.urandom(32)).decode("ascii")
    path.write_text(
        json.dumps({"active_version": "v1", "keys": {"v1": kek}}),
        encoding="utf-8",
    )
    return LocalKeyProvider(path)


@pytest.fixture(scope="module")
def pg_scrub_env() -> dict[str, str]:
    if not which("psql"):
        pytest.skip("psql not installed")
    app_sql = Path(
        os.environ.get(
            "GOLIATH_APP_SQL_DIR",
            str(REPO_ROOT / "_goliathapp" / "workflow_engine" / "sql_pg"),
        )
    )
    omics_apply = REPO_ROOT / "workflow_engine" / "sql_pg" / "apply_schema.sh"
    if not (app_sql / "apply_schema.sh").is_file() or not omics_apply.is_file():
        pytest.skip("schema apply scripts missing")

    env = os.environ.copy()
    env.setdefault("PGHOST", os.environ.get("POSTGRES_HOST", "localhost"))
    env.setdefault("PGPORT", os.environ.get("POSTGRES_PORT", "5432"))
    env.setdefault("PGUSER", os.environ.get("POSTGRES_USER", "postgres"))
    env.setdefault("PGDATABASE", os.environ.get("POSTGRES_DB", "goliath_omics_ci"))
    if env.get("POSTGRES_PASSWORD"):
        env["PGPASSWORD"] = env["POSTGRES_PASSWORD"]
    env.setdefault("PGPASSWORD", os.environ.get("PGPASSWORD", "methyl"))

    probe = subprocess.run(
        ["psql", "-q", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", "SELECT 1"],
        env=env,
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        pytest.skip("PostgreSQL not reachable")

    subprocess.run(["bash", str(app_sql / "apply_schema.sh")], env=env, check=True, cwd=str(app_sql))
    subprocess.run(["bash", str(omics_apply)], env=env, check=True, cwd=str(omics_apply.parent))
    seed_env = {**env, "PYTHONPATH": str(REPO_ROOT / "src")}
    subprocess.run(
        [sys.executable, "-m", "goliath_omics.seed.meta_classes"],
        env=seed_env,
        check=True,
        cwd=str(REPO_ROOT),
    )
    return env


def _psql(sql: str, env: dict[str, str]) -> str:
    proc = subprocess.run(
        ["psql", "-q", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", sql],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr or proc.stdout)
    return proc.stdout.strip()


def _connect(env: dict[str, str]) -> psycopg.Connection[Any]:
    return psycopg.connect(
        host=env["PGHOST"],
        port=int(env["PGPORT"]),
        dbname=env["PGDATABASE"],
        user=env["PGUSER"],
        password=env["PGPASSWORD"],
    )


def _create_scope_and_admin_session(env: dict[str, str], tag: str) -> tuple[int, int, str]:
    org_row = _psql(f"SELECT * FROM portal.sp_organization_create({_sql_lit('Org-' + tag)})", env)
    _org_id, scope_id_str = org_row.split("|")
    scope_id = int(scope_id_str)

    email = f"secadmin-{tag.lower()}@goliath.example"
    uid = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Users" (email, "FullName", "Active")
            VALUES ({_sql_lit(email)}, {_sql_lit('SecAdmin ' + tag)}, 1)
            RETURNING "ID"
            """,
            env,
        )
    )
    role_id = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Roles" ("Name", "BypassScope")
            VALUES ({_sql_lit('secadmin_' + tag.lower())}, false)
            RETURNING "ID"
            """,
            env,
        )
    )
    perms = [
        "platform.security.admin",
        "meta.object.read",
        "meta.object.write",
        "meta.schema.read",
        "meta.restricted.read",
    ]
    perm_list = ", ".join(_sql_lit(p) for p in perms)
    _psql(
        f"""
        INSERT INTO "RBAC"."Role_Permissions" ("RoleID", "PermissionID")
        SELECT {role_id}, p."ID"
        FROM "RBAC"."Permissions" p
        WHERE p."Name" IN ({perm_list})
        ON CONFLICT DO NOTHING
        """,
        env,
    )
    _psql(
        f"""
        INSERT INTO "RBAC"."UserRoleGrants" ("UserID", "RoleID", "GrantType", "ScopeID", "Active", "GrantedAtUtc")
        VALUES ({uid}, {role_id}, 'DIRECT', {scope_id}, true, now())
        """,
        env,
    )
    _psql("SELECT portal.sp_security_meta_refresh_cache()", env)
    _psql(
        f"""
        INSERT INTO portal.security_grant_cache (
          grant_obj_id, user_id, role_id, scope_id, active, revoked_at_utc, bypass_scope
        )
        VALUES (-{uid}, {uid}, {role_id}, {scope_id}, true, NULL, false)
        ON CONFLICT DO NOTHING
        """,
        env,
    )
    tok = f"tok-secadmin-{tag}"
    sess_id = int(
        _psql(
            f"""
            INSERT INTO "RBAC"."Sessions" (
              "UserID", "Created", "ActiveScopeID", "AuthenticatedAtUtc", "MfaVerified"
            )
            VALUES ({uid}, now(), {scope_id}, now(), true)
            RETURNING "ID"
            """,
            env,
        )
    )
    _psql(
        f'INSERT INTO "RBAC"."Session_Roles" ("SessionID", "RoleID") VALUES ({sess_id}, {role_id})',
        env,
    )
    _psql(
        f"""
        INSERT INTO "RBAC"."SessionTokens" (
          "SessionID", "TokenHash", "ExpiresAtUtc", "LastRefreshedAtUtc"
        )
        VALUES ({sess_id}, wf.wf_sha256_text({_sql_lit(tok)}), now() + interval '8 hours', now())
        """,
        env,
    )
    return scope_id, uid, tok


def _create_institution(env: dict[str, str], tag: str, admin_uid: int) -> int:
    inst_id = int(
        _psql(
            f"""
            INSERT INTO portal."Institutions" ("Name")
            VALUES ({_sql_lit('Inst-' + tag)})
            RETURNING "ID"
            """,
            env,
        )
    )
    _psql(
        f"""
        SELECT omics_clinical.sp_institution_code_attest(
          {inst_id}, {admin_uid}, 'v1', true, true, true,
          now() + interval '365 days', {_sql_lit('a' * 64)}
        )
        """,
        env,
    )
    return inst_id


def _seed_legacy_plaintext_patient_with_history(
    env: dict[str, str],
    *,
    inst_id: int,
    scope_id: int,
    patient_code: str,
    legacy_external_id: str,
    legacy_year_born: int,
) -> tuple[int, int]:
    """Simulate a pre-PR-A patient that has plaintext in live rows AND both history tables."""
    pat_id = int(
        _psql(
            f"""
            ALTER TABLE portal."Patients" DISABLE TRIGGER trg_patients_forbid_plaintext_restricted;
            INSERT INTO portal."Patients" ("InstitutionID", "Name", "Sex", "ExternalID", "YearBorn")
            VALUES ({inst_id}, {_sql_lit(patient_code)}, 'F', {_sql_lit(legacy_external_id)}, {legacy_year_born})
            RETURNING "ID";
            ALTER TABLE portal."Patients" ENABLE TRIGGER trg_patients_forbid_plaintext_restricted;
            """.replace('RETURNING "ID";', 'RETURNING "ID"'),
            env,
        )
        if False
        else _psql(
            f"""
            DO $$
            BEGIN
              ALTER TABLE portal."Patients" DISABLE TRIGGER trg_patients_forbid_plaintext_restricted;
              INSERT INTO portal."Patients" ("InstitutionID", "Name", "Sex", "ExternalID", "YearBorn")
              VALUES ({inst_id}, {_sql_lit(patient_code)}, 'F', {_sql_lit(legacy_external_id)}, {legacy_year_born});
              ALTER TABLE portal."Patients" ENABLE TRIGGER trg_patients_forbid_plaintext_restricted;
            END $$;
            SELECT "ID" FROM portal."Patients" WHERE "InstitutionID" = {inst_id} AND "Name" = {_sql_lit(patient_code)};
            """,
            env,
        )
    )

    # Mirror creates the Meta object (with NULL restricted fields); bind to scope.
    meta_obj_id = int(_psql(f"SELECT omics_clinical.sp_meta_mirror_patient({pat_id})", env))
    _psql(
        f"""
        INSERT INTO portal."ScopedMetaObjects" ("ObjID", "ScopeID")
        VALUES ({meta_obj_id}, {scope_id})
        ON CONFLICT ("ObjID") DO UPDATE SET "ScopeID" = EXCLUDED."ScopeID"
        """,
        env,
    )

    # Inject a pre-G1 plaintext Meta.ObjValues write (which also triggers Meta.ObjValuesHistory).
    _psql(
        f"""
        DO $$
        DECLARE
          v_cls integer;
        BEGIN
          SELECT "ID" INTO v_cls FROM "Meta"."Classes" WHERE "Name" = 'omics/Patient';
          ALTER TABLE "Meta"."ObjValues" DISABLE TRIGGER trg_meta_objvalues_restricted_ciphertext;
          UPDATE "Meta"."ObjValues"
          SET "Data" = "Data" || jsonb_build_object(
            'external_id', {_sql_lit(legacy_external_id)},
            'year_born', {legacy_year_born}
          )
          WHERE "ObjID" = {meta_obj_id} AND "ClassID" = v_cls;
          ALTER TABLE "Meta"."ObjValues" ENABLE TRIGGER trg_meta_objvalues_restricted_ciphertext;
        END $$;
        """,
        env,
    )

    # Inject a pre-PR-A record_history baseline row that still captured ExternalID + YearBorn.
    _psql(
        f"""
        INSERT INTO omics_clinical.record_history (
          table_name, row_key, op, before_doc, after_doc
        ) VALUES (
          'portal.Patients',
          jsonb_build_object('ID', {pat_id}),
          'baseline',
          NULL,
          jsonb_build_object(
            'ID', {pat_id},
            'Name', {_sql_lit(patient_code)},
            'ExternalID', {_sql_lit(legacy_external_id)},
            'YearBorn', {legacy_year_born}
          )
        )
        """,
        env,
    )
    return pat_id, meta_obj_id


def test_history_scrub_precondition_dry_run_apply_idempotency_audit_and_recurrence(
    pg_scrub_env: dict[str, str],
    tmp_path: Path,
) -> None:
    tag = _safe_tag()
    scope_id, admin_uid, admin_token = _create_scope_and_admin_session(pg_scrub_env, tag)
    inst_id = _create_institution(pg_scrub_env, tag, admin_uid)
    kp = _make_local_key_provider(tmp_path / "kek.json")

    # Synthetic patient 1: will be migrated via PR-A so live object has $goliath_enc=v1 envelopes.
    pat1_code = f"PT-{tag}A"
    pat1_ext = f"EXT-{tag}A"
    pat1_yb = 1978
    pat1_id, meta1_id = _seed_legacy_plaintext_patient_with_history(
        pg_scrub_env,
        inst_id=inst_id,
        scope_id=scope_id,
        patient_code=pat1_code,
        legacy_external_id=pat1_ext,
        legacy_year_born=pat1_yb,
    )

    # Synthetic patient 2: migrated via PR-A, then live Meta restricted values cleared to NULL
    # to test fallback to the fixed redaction marker [REDACTED].
    pat2_code = f"PT-{tag}B"
    pat2_ext = f"EXT-{tag}B"
    pat2_yb = 1984
    pat2_id, meta2_id = _seed_legacy_plaintext_patient_with_history(
        pg_scrub_env,
        inst_id=inst_id,
        scope_id=scope_id,
        patient_code=pat2_code,
        legacy_external_id=pat2_ext,
        legacy_year_born=pat2_yb,
    )

    # 1. Fail-closed precondition: --apply MUST refuse while live Patient plaintext exists.
    audit_count_before = int(
        _psql(
            f"SELECT count(*) FROM portal.security_admin_audit "
            f"WHERE action_code = {_sql_lit(SCRUB_AUDIT_ACTION_CODE)}",
            pg_scrub_env,
        )
    )
    with _connect(pg_scrub_env) as conn:
        with pytest.raises(RuntimeError, match="Refusing to scrub Patient history"):
            scrub_patient_restricted_history(conn, admin_token, apply=True)

    assert (
        int(
            _psql(
                f"SELECT count(*) FROM portal.security_admin_audit "
                f"WHERE action_code = {_sql_lit(SCRUB_AUDIT_ACTION_CODE)}",
                pg_scrub_env,
            )
        )
        == audit_count_before
    )

    # Run PR-A migration so all live rows are encrypted and legacy SQL columns are NULL.
    with _connect(pg_scrub_env) as conn:
        mig_report = migrate_patient_restricted_fields(
            conn, admin_token, apply=True, key_provider=kp
        )
        conn.commit()
    assert mig_report.patients_with_plaintext_after == 0
    assert mig_report.live_meta_unencrypted_after == 0

    # Clear live restricted values on patient 2's Meta object so patient 2 has no live envelope.
    with _connect(pg_scrub_env) as conn:
        write_patient_restricted_fields(
            conn,
            admin_token,
            pat2_id,
            external_id=None,
            year_born=None,
            key_provider=kp,
        )
        conn.commit()

    # Capture total history row counts before scrub (no rows may ever be deleted).
    meta_hist_total_before = int(_psql('SELECT count(*) FROM "Meta"."ObjValuesHistory"', pg_scrub_env))
    rec_hist_total_before = int(_psql("SELECT count(*) FROM omics_clinical.record_history", pg_scrub_env))

    # 2. Dry-run: reports plaintext counts per table, performs ZERO writes.
    with _connect(pg_scrub_env) as conn:
        dry_report = scrub_patient_restricted_history(conn, admin_token, apply=False)

    assert dry_report.mode == "dry-run"
    assert dry_report.audit_id is None
    assert dry_report.live_patients_plaintext == 0
    assert dry_report.live_meta_plaintext == 0
    dry_by_table = {t.table: t for t in dry_report.tables}
    assert dry_by_table[META_HISTORY_TABLE].rows_with_plaintext_before >= 2
    assert dry_by_table[META_HISTORY_TABLE].rows_scrubbed == 0
    assert dry_by_table[RECORD_HISTORY_TABLE].rows_with_plaintext_before >= 2
    assert dry_by_table[RECORD_HISTORY_TABLE].rows_scrubbed == 0
    assert (
        int(
            _psql(
                f"SELECT count(*) FROM portal.security_admin_audit "
                f"WHERE action_code = {_sql_lit(SCRUB_AUDIT_ACTION_CODE)}",
                pg_scrub_env,
            )
        )
        == audit_count_before
    )

    # 3. Apply: redacts plaintext in place (live envelope when available, else [REDACTED]),
    #    preserves all history rows, keeps H1 ledger verification at 0, and writes audit entry.
    with _connect(pg_scrub_env) as conn:
        apply_report = scrub_patient_restricted_history(conn, admin_token, apply=True)

    assert apply_report.mode == "apply"
    assert apply_report.audit_id is not None
    assert apply_report.ledger_verify_failures_all == 0
    apply_by_table = {t.table: t for t in apply_report.tables}
    assert apply_by_table[META_HISTORY_TABLE].rows_scrubbed >= 2
    assert apply_by_table[META_HISTORY_TABLE].fields_replaced_with_envelope >= 2
    assert apply_by_table[META_HISTORY_TABLE].fields_replaced_with_redacted_marker >= 2
    assert apply_by_table[META_HISTORY_TABLE].rows_with_plaintext_after == 0
    assert apply_by_table[META_HISTORY_TABLE].ledger_verify_failures == 0
    assert apply_by_table[RECORD_HISTORY_TABLE].rows_scrubbed >= 2
    assert apply_by_table[RECORD_HISTORY_TABLE].fields_replaced_with_envelope >= 2
    assert apply_by_table[RECORD_HISTORY_TABLE].fields_replaced_with_redacted_marker >= 2
    assert apply_by_table[RECORD_HISTORY_TABLE].rows_with_plaintext_after == 0
    assert apply_by_table[RECORD_HISTORY_TABLE].ledger_verify_failures == 0

    # Never delete whole history rows.
    assert int(_psql('SELECT count(*) FROM "Meta"."ObjValuesHistory"', pg_scrub_env)) == meta_hist_total_before
    assert int(_psql("SELECT count(*) FROM omics_clinical.record_history", pg_scrub_env)) == rec_hist_total_before

    # Verify Patient 1 history rows hold the live $goliath_enc=v1 envelopes.
    with _connect(pg_scrub_env) as conn:
        with conn.cursor() as cur:
            cur.execute(
                'SELECT "Data" FROM "Meta"."ObjValues" '
                'WHERE "ObjID" = %s '
                '  AND "ClassID" = (SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = \'omics/Patient\')',
                (meta1_id,),
            )
            live1_doc = cur.fetchone()[0]
            assert is_encrypted_envelope(live1_doc["external_id"])
            assert is_encrypted_envelope(live1_doc["year_born"])

            cur.execute(
                'SELECT "DataAfter" FROM "Meta"."ObjValuesHistory" '
                'WHERE "ObjID" = %s '
                '  AND "LevelClassID" = (SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = \'omics/Patient\') '
                '  AND "DataAfter" IS NOT NULL',
                (meta1_id,),
            )
            hist1_meta_docs = [r[0] for r in cur.fetchall()]
            assert any(d.get("external_id") == live1_doc["external_id"] for d in hist1_meta_docs)
            assert any(d.get("year_born") == live1_doc["year_born"] for d in hist1_meta_docs)
            for d in hist1_meta_docs:
                assert d.get("external_id") != pat1_ext
                assert d.get("year_born") != pat1_yb

            cur.execute(
                "SELECT after_doc FROM omics_clinical.record_history "
                "WHERE table_name = 'portal.Patients' AND row_key = jsonb_build_object('ID', %s) "
                "AND op = 'baseline'",
                (pat1_id,),
            )
            rec1_doc = cur.fetchone()[0]
            assert rec1_doc["ExternalID"] == live1_doc["external_id"]
            assert rec1_doc["YearBorn"] == live1_doc["year_born"]

            # Verify Patient 2 history rows fell back to [REDACTED].
            cur.execute(
                'SELECT "DataAfter" FROM "Meta"."ObjValuesHistory" '
                'WHERE "ObjID" = %s '
                '  AND "LevelClassID" = (SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = \'omics/Patient\') '
                '  AND "DataAfter" IS NOT NULL',
                (meta2_id,),
            )
            hist2_meta_docs = [r[0] for r in cur.fetchall()]
            assert any(d.get("external_id") == REDACTED_HISTORY_MARKER for d in hist2_meta_docs)
            assert any(d.get("year_born") == REDACTED_HISTORY_MARKER for d in hist2_meta_docs)

            cur.execute(
                "SELECT after_doc FROM omics_clinical.record_history "
                "WHERE table_name = 'portal.Patients' AND row_key = jsonb_build_object('ID', %s) "
                "AND op = 'baseline'",
                (pat2_id,),
            )
            rec2_doc = cur.fetchone()[0]
            assert rec2_doc["ExternalID"] == REDACTED_HISTORY_MARKER
            assert rec2_doc["YearBorn"] == REDACTED_HISTORY_MARKER

            # Verify global H1 ledger integrity.
            cur.execute("SELECT count(*) FROM portal.fn_ledger_verify_all()")
            assert cur.fetchone()[0] == 0

            # 4. Verify scrub audit entry (who / when UTC / counts) and NO value logging.
            cur.execute(
                "SELECT actor_user_id, session_id, action_code, payload, created_at_utc "
                "FROM portal.security_admin_audit WHERE audit_id = %s",
                (apply_report.audit_id,),
            )
            a_uid, a_sid, a_code, a_payload, a_ts = cur.fetchone()
            assert a_uid == admin_uid
            assert a_sid == apply_report.actor_session_id
            assert a_code == SCRUB_AUDIT_ACTION_CODE
            assert a_ts is not None
            payload_text = json.dumps(a_payload)
            report_text = json.dumps(apply_report.to_dict())
            for secret in (
                pat1_ext,
                str(pat1_yb),
                pat2_ext,
                str(pat2_yb),
                live1_doc["external_id"]["ciphertext_b64"],
                live1_doc["year_born"]["ciphertext_b64"],
            ):
                assert secret not in payload_text
                assert secret not in report_text

    # 5. Idempotency: re-running dry-run and apply finds 0 plaintext rows and scrubs 0 rows.
    with _connect(pg_scrub_env) as conn:
        dry_again = scrub_patient_restricted_history(conn, admin_token, apply=False)
        apply_again = scrub_patient_restricted_history(conn, admin_token, apply=True)

    for rep in (dry_again, apply_again):
        assert rep.ledger_verify_failures_all == 0
        for tbl in rep.tables:
            assert tbl.rows_with_plaintext_before == 0
            assert tbl.rows_scrubbed == 0
            assert tbl.rows_with_plaintext_after == 0

    # 6. Prevent recurrence: subsequent Patient updates write NO plaintext to either history table.
    new_ext = f"EXT-{tag}NEW"
    new_yb = 1991
    with _connect(pg_scrub_env) as conn:
        with conn.cursor() as cur:
            cur.execute(
                'UPDATE portal."Patients" SET "Sex" = %s WHERE "ID" = %s',
                ("M", pat1_id),
            )
            cur.execute("SELECT omics_clinical.sp_meta_mirror_patient(%s)", (pat1_id,))
        write_patient_restricted_fields(
            conn,
            admin_token,
            pat1_id,
            external_id=new_ext,
            year_born=new_yb,
            key_provider=kp,
        )
        conn.commit()

        with conn.cursor() as cur:
            # record_history must never capture ExternalID or YearBorn on new updates.
            cur.execute(
                "SELECT before_doc, after_doc FROM omics_clinical.record_history "
                "WHERE table_name = 'portal.Patients' AND row_key = jsonb_build_object('ID', %s) "
                "AND op = 'update'",
                (pat1_id,),
            )
            upd_rows = cur.fetchall()
            assert len(upd_rows) >= 1
            for b_doc, a_doc in upd_rows:
                for doc in (b_doc, a_doc):
                    if doc is not None:
                        assert "ExternalID" not in doc
                        assert "YearBorn" not in doc

            # Meta.ObjValuesHistory must only store $goliath_enc=v1 ciphertext (never plaintext).
            cur.execute(
                'SELECT "DataBefore", "DataAfter" FROM "Meta"."ObjValuesHistory" '
                'WHERE "ObjID" = %s ORDER BY "HistoryID" DESC LIMIT 3',
                (meta1_id,),
            )
            recent_meta_hist = cur.fetchall()
            assert len(recent_meta_hist) >= 1
            for b_doc, a_doc in recent_meta_hist:
                for doc in (b_doc, a_doc):
                    if doc is None:
                        continue
                    for fld in ("external_id", "year_born"):
                        val = doc.get(fld)
                        assert val is None or is_encrypted_envelope(val)
                        assert val != new_ext and val != new_yb

    # Dry-run after recurrence updates still finds 0 plaintext in both history tables.
    with _connect(pg_scrub_env) as conn:
        post_upd_dry = scrub_patient_restricted_history(conn, admin_token, apply=False)
    for tbl in post_upd_dry.tables:
        assert tbl.rows_with_plaintext_before == 0

    # 7. CLI dry-run smoke test (no plaintext in stdout).
    tok_file = tmp_path / "session.token"
    tok_file.write_text(admin_token, encoding="utf-8")
    cli_env = {**pg_scrub_env, "PYTHONPATH": str(REPO_ROOT / "src")}
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "scrub_patient_restricted_history.py"),
            "--session-token-file",
            str(tok_file),
        ],
        env=cli_env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 and "PGSSLMODE" in (proc.stderr or ""):
        # Local CI without TLS root cert configured in PGSSLMODE; verify CLI fails closed on TLS.
        assert "verify-full" in proc.stderr or "ssl" in proc.stderr.lower()
    else:
        assert proc.returncode == 0, proc.stderr
        parsed = json.loads(proc.stdout)
        assert parsed["mode"] == "dry-run"
        assert new_ext not in proc.stdout
        assert str(new_yb) not in proc.stdout


def test_history_scrub_fails_closed_on_live_meta_plaintext_and_non_admin_session(
    pg_scrub_env: dict[str, str],
) -> None:
    tag = _safe_tag()
    scope_id, admin_uid, admin_token = _create_scope_and_admin_session(pg_scrub_env, tag)
    inst_id = _create_institution(pg_scrub_env, tag, admin_uid)

    # Create a patient with NULL SQL columns, then plant live plaintext ONLY in Meta.ObjValues.
    pat_code = f"PT-{tag}M"
    pat_id = int(
        _psql(
            f"""
            INSERT INTO portal."Patients" ("InstitutionID", "Name", "Sex")
            VALUES ({inst_id}, {_sql_lit(pat_code)}, 'F')
            RETURNING "ID"
            """,
            pg_scrub_env,
        )
    )
    meta_obj_id = int(_psql(f"SELECT omics_clinical.sp_meta_mirror_patient({pat_id})", pg_scrub_env))
    _psql(
        f"""
        INSERT INTO portal."ScopedMetaObjects" ("ObjID", "ScopeID")
        VALUES ({meta_obj_id}, {scope_id})
        ON CONFLICT ("ObjID") DO UPDATE SET "ScopeID" = EXCLUDED."ScopeID"
        """,
        pg_scrub_env,
    )

    try:
        _psql(
            f"""
            DO $$
            DECLARE v_cls integer;
            BEGIN
              SELECT "ID" INTO v_cls FROM "Meta"."Classes" WHERE "Name" = 'omics/Patient';
              ALTER TABLE "Meta"."ObjValues" DISABLE TRIGGER trg_meta_objvalues_restricted_ciphertext;
              UPDATE "Meta"."ObjValues"
              SET "Data" = "Data" || jsonb_build_object('external_id', {_sql_lit('META-PT-' + tag)})
              WHERE "ObjID" = {meta_obj_id} AND "ClassID" = v_cls;
              ALTER TABLE "Meta"."ObjValues" ENABLE TRIGGER trg_meta_objvalues_restricted_ciphertext;
            END $$;
            """,
            pg_scrub_env,
        )

        # Must fail closed when live Meta.ObjValues still has plaintext (even though portal.Patients is NULL).
        with _connect(pg_scrub_env) as conn:
            with pytest.raises(RuntimeError, match="live Meta.ObjValues=1"):
                scrub_patient_restricted_history(conn, admin_token, apply=True)
    finally:
        # Clean up planted live Meta plaintext so subsequent tests see a clean DB.
        _psql(
            f"""
            UPDATE "Meta"."ObjValues"
            SET "Data" = "Data" || jsonb_build_object('external_id', NULL)
            WHERE "ObjID" = {meta_obj_id}
              AND "ClassID" = (SELECT "ID" FROM "Meta"."Classes" WHERE "Name" = 'omics/Patient')
            """,
            pg_scrub_env,
        )

    # Non-security-admin session must be rejected even on dry-run.
    with _connect(pg_scrub_env) as conn:
        with pytest.raises(psycopg.DatabaseError):
            scrub_patient_restricted_history(conn, "invalid-non-admin-token", apply=False)

