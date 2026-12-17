"""HIPAA Phase E-2 tests for S6 (Provider access logging & ingestion), S7 (Reconciliation),
S8 (Stores that cannot log every access), S9 (Tier-2 content scan), and S10 (Retention & deletion).
"""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from pathlib import Path
from shutil import which

import pytest

from methyl_domain.storage_monitoring import (
    parse_json_provider_log,
    parse_s3_server_access_log,
    scan_results_row,
    scan_tier2_storage_artifact,
    scan_tier2_text,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
LEGACY_SQL_DIR = REPO_ROOT / "workflow_engine" / "sql_pg"


def _safe_tag() -> str:
    """Letter-rich unique tag that can never form a 6-digit O22 MRN run."""
    parts = [uuid.uuid4().hex[:3], uuid.uuid4().hex[:3]]
    return f"E2A{parts[0]}B{parts[1]}".upper()


def _sql_lit(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


# ---------------------------------------------------------------------------
# Pure-Python unit tests (S6 synthetic log parsing & S9 Tier-2 content scan)
# ---------------------------------------------------------------------------
def test_s6_parse_synthetic_s3_and_json_provider_logs() -> None:
    key1 = f"STUDY01/{uuid.uuid4()}.fastq.gz"
    key2 = f"STUDY01/{uuid.uuid4()}.h5"
    s3_log = (
        f'owner1 goliath-omics [12/Dec/2026:10:00:00 +0000] 198.51.100.10 '
        f'arn:aws:sts::111122223333:assumed-role/worker-lease-a REQ001 '
        f'REST.PUT.OBJECT {key1} "PUT /{key1} HTTP/1.1" 200 - 4096\n'
        f'owner1 goliath-omics [12/Dec/2026:10:05:00 +0000] 198.51.100.11 '
        f'arn:aws:sts::111122223333:assumed-role/worker-lease-b REQ002 '
        f'REST.GET.OBJECT {key2} "GET /{key2} HTTP/1.1" 403 - -\n'
    )
    parsed = parse_s3_server_access_log(s3_log)
    assert len(parsed) == 2
    assert parsed[0].operation == "write"
    assert parsed[0].object_key == key1
    assert parsed[0].result == "allowed"
    assert parsed[0].bytes_transferred == 4096
    assert parsed[1].operation == "read"
    assert parsed[1].result == "denied"
    assert parsed[1].http_status == 403

    jsonl = "\n".join(
        [
            json.dumps(
                {
                    "provider_event_id": "EVT-1",
                    "requester": "partner-reader",
                    "operation": "read",
                    "object_key": key1,
                    "accessed_at_utc": "2026-12-12T10:10:00Z",
                    "result": "allowed",
                    "bytes_transferred": 1024,
                }
            )
        ]
    )
    parsed_json = parse_json_provider_log(jsonl)
    assert len(parsed_json) == 1
    assert parsed_json[0].object_key == key1

    # Provider logs carrying object content are strictly refused.
    bad_jsonl = json.dumps(
        {
            "provider_event_id": "EVT-BAD",
            "requester": "partner-reader",
            "operation": "read",
            "object_key": key1,
            "accessed_at_utc": "2026-12-12T10:10:00Z",
            "content": "ACGTACGT",
        }
    )
    with pytest.raises(ValueError, match="provider_log_must_not_contain_object_content"):
        parse_json_provider_log(bad_jsonl)


def test_s9_python_tier2_content_scanner_detects_planted_phi_without_echoing_values() -> None:
    clean_key = f"STUDY01/{uuid.uuid4()}.fastq.gz"
    clean_findings = scan_tier2_storage_artifact(
        object_key=clean_key,
        provider_metadata={"content-sha256": "a" * 64, "format-version": "1"},
        manifest_text=f"object_key={clean_key}\nformat_version=1\n",
        log_text="status=ok bytes=4096\n",
        storage_audit_keys=[("audit:1", clean_key)],
    )
    assert clean_findings == []

    # Planted personal name & full date across key, manifest, metadata, and audit key.
    planted_name = "Alice Johnson"
    planted_date = "1984-07-19"
    dirty_findings = scan_tier2_storage_artifact(
        object_key=f"STUDY01/Alice_Johnson_{planted_date}.fastq.gz",
        provider_metadata={"content-sha256": "a" * 64, "patient-name": planted_name},
        manifest_text=f"sample=TST-AB12\ncollected={planted_date}\nowner={planted_name}\n",
        storage_audit_keys=[("audit:2", f"STUDY01/patient_{planted_date}.h5")],
    )
    rules = {f.rule_hit for f in dirty_findings}
    assert "phi_full_date" in rules
    assert "phi_personal_name" in rules
    assert "disallowed_provider_metadata_key" in rules
    # Closed rule codes only — raw PHI must never appear in findings.
    serialized = repr(dirty_findings)
    assert planted_name not in serialized
    assert planted_date not in serialized

    assert scan_tier2_text("contact@hospital.example") == "phi_email"
    assert scan_tier2_text("123-45-6789") == "phi_ssn"
    assert scan_tier2_text("March 14, 1991") == "phi_full_date"

    row_findings = scan_results_row(
        {
            "subject_code": "TST-K9M2",
            "sample_code": "SMP-P4Q7",
            "age_at_collection": 95,
            "contracted_values": {"note": planted_name, "visit": planted_date},
        },
        row_ref="rec:1",
    )
    row_rules = {f.rule_hit for f in row_findings}
    assert {"safe_harbor_age_gt_90", "phi_personal_name", "phi_full_date"}.issubset(row_rules)


# ---------------------------------------------------------------------------
# PostgreSQL fixture for S6, S7, S8, S9, and S10 integration tests
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def pg_phase_e2_env() -> dict[str, str]:
    if not which("psql"):
        pytest.skip("psql not installed")
    app_sql = Path(
        os.environ.get(
            "GOLIATH_APP_SQL_DIR",
            REPO_ROOT / "_goliathapp" / "workflow_engine" / "sql_pg",
        )
    )
    omics_apply = LEGACY_SQL_DIR / "apply_schema.sh"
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
    proc = subprocess.run(
        ["psql", "-q", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", "SELECT 1"],
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        pytest.skip("PostgreSQL not reachable")
    subprocess.run(["bash", str(app_sql / "apply_schema.sh")], env=env, check=True, cwd=str(app_sql))
    subprocess.run(["bash", str(omics_apply)], env=env, check=True, cwd=str(omics_apply.parent))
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


def _create_admin_session(env: dict[str, str], *, tag: str, scope_id: int) -> tuple[int, str]:
    email = f"sec-{tag.lower()}@goliath.example"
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
            """SELECT "ID" FROM "RBAC"."Roles" WHERE "Name" = 'god_architect' LIMIT 1""",
            env,
        )
    )
    _psql(
        f"""
        INSERT INTO "RBAC"."Role_Permissions" ("RoleID", "PermissionID")
        SELECT {role_id}, p."ID"
        FROM "RBAC"."Permissions" p
        WHERE p."Name" = 'platform.security.admin'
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
        VALUES (-{uid}, {uid}, {role_id}, {scope_id}, true, NULL, true)
        ON CONFLICT DO NOTHING
        """,
        env,
    )
    tok = f"sec-tok-{tag}"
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
        f"""
        INSERT INTO "RBAC"."Session_Roles" ("SessionID", "RoleID")
        VALUES ({sess_id}, {role_id})
        """,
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
    _psql(
        f"""
        SELECT * FROM portal.sp_session_record_step_up(
          {_sql_lit(tok)}, ARRAY['mfa'], 'urn:mfa', now()
        )
        """,
        env,
    )
    return uid, tok


def _create_scope(env: dict[str, str], tag: str) -> int:
    org_row = _psql(f"SELECT * FROM portal.sp_organization_create({_sql_lit('Org-' + tag)})", env)
    _org_id, scope_id_str = org_row.split("|")
    return int(scope_id_str)


def _seed_storage_locations(env: dict[str, str], tag: str) -> dict[str, int]:
    """Create logged S3 location, RunPod /work (no_study_data), myQNAPcloud (ciphertext_only), and ephemeral scratch."""
    v_b2 = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_vendor_upsert(
              {_sql_lit('b2-' + tag.lower())}, 'Backblaze B2', 'signed', now(),
              {_sql_lit('a' * 64)}, 'BAA signed'
            )
            """,
            env,
        )
    )
    v_rp = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_vendor_upsert(
              {_sql_lit('rp-' + tag.lower())}, 'RunPod', 'available_conditional', now(),
              NULL, 'No BAA'
            )
            """,
            env,
        )
    )
    v_qnap = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_vendor_upsert(
              {_sql_lit('qnap-' + tag.lower())}, 'myQNAPcloud', 'unverified', now(),
              NULL, 'Unverified'
            )
            """,
            env,
        )
    )
    loc_b2 = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_location_upsert(
              {_sql_lit('b2-logged-' + tag.lower())}, 'B2 Logged Store', {v_b2},
              's3_compatible', 2::smallint,
              'https://s3.us-east-005.backblazeb2.com/goliath-study',
              {_sql_lit('b2-bucket-' + tag.lower())}, 'us-east-005',
              NULL, NULL, {_sql_lit('ep-b2-' + tag.lower())},
              true, true, true, now(), 'ACTIVE', 'provider_logged', 'Server access logging enabled'
            )
            """,
            env,
        )
    )
    loc_work = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_location_upsert(
              {_sql_lit('rp-work-' + tag.lower())}, 'RunPod /work', {v_rp},
              'network_volume', 2::smallint, 'mount:///work',
              NULL, NULL, NULL, NULL, NULL,
              false, false, false, now(), 'ACTIVE', 'no_study_data', 'S8(a): releases/refs/caches only'
            )
            """,
            env,
        )
    )
    loc_qnap = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_location_upsert(
              {_sql_lit('qnap-ct-' + tag.lower())}, 'myQNAPcloud Archive', {v_qnap},
              's3_compatible', 2::smallint, 'https://s3.us-east-1.myqnapcloud.io/archive',
              {_sql_lit('qnap-bucket-' + tag.lower())}, 'us-east-1',
              NULL, NULL, {_sql_lit('ep-qnap-' + tag.lower())},
              false, false, false, now(), 'ACTIVE', 'ciphertext_only', 'S8(b): S4 ciphertext only'
            )
            """,
            env,
        )
    )
    loc_disk = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_location_upsert(
              {_sql_lit('rp-disk-' + tag.lower())}, 'RunPod Container Disk', {v_rp},
              'container_disk', 2::smallint, 'local:///tmp/scratch',
              NULL, NULL, NULL, NULL, NULL,
              false, false, false, now(), 'ACTIVE', 'container_disk_ephemeral', 'O6 ephemeral scratch'
            )
            """,
            env,
        )
    )
    return {
        "b2": loc_b2,
        "work": loc_work,
        "qnap": loc_qnap,
        "disk": loc_disk,
    }


# ---------------------------------------------------------------------------
# Meta classes & methods registration check
# ---------------------------------------------------------------------------
def test_pg_phase_e2_meta_classes_and_methods_registered(pg_phase_e2_env: dict[str, str]) -> None:
    env = pg_phase_e2_env
    classes = _psql(
        """
        SELECT "Name" || ':' || "AuditReads"::text
        FROM "Meta"."Classes"
        WHERE "Name" IN (
          'omics/ProviderLogSource',
          'omics/StorageReconciliation',
          'omics/StorageRetentionPolicy'
        )
        ORDER BY "Name"
        """,
        env,
    ).splitlines()
    assert classes == [
        "omics/ProviderLogSource:true",
        "omics/StorageReconciliation:true",
        "omics/StorageRetentionPolicy:true",
    ]

    methods = _psql(
        """
        SELECT c."Name" || '.' || m."Name" || ':' || m."ImplKind"
        FROM "Meta"."Methods" m
        JOIN "Meta"."Classes" c ON c."ID" = m."ClassID"
        WHERE (c."Name" IN (
                 'omics/ProviderLogSource',
                 'omics/StorageReconciliation',
                 'omics/StorageRetentionPolicy'
               ))
           OR (c."Name" = 'omics/StorageLocation' AND m."Name" = 'SetNonLoggingPolicy')
           OR (c."Name" = 'omics/StoredObject' AND m."Name" = 'ScanMetadata')
           OR (c."Name" = 'omics/ResultsIntake' AND m."Name" = 'Rescan')
        ORDER BY c."Name", m."Name"
        """,
        env,
    ).splitlines()
    assert methods == [
        "omics/ProviderLogSource.CheckDeliveryGap:sql",
        "omics/ProviderLogSource.Ingest:sql",
        "omics/ProviderLogSource.Upsert:sql",
        "omics/ResultsIntake.Rescan:sql",
        "omics/StorageLocation.SetNonLoggingPolicy:sql",
        "omics/StorageReconciliation.Escalate:sql",
        "omics/StorageReconciliation.Run:sql",
        "omics/StorageRetentionPolicy.PurgeExpired:sql",
        "omics/StorageRetentionPolicy.ShredSubject:sql",
        "omics/StorageRetentionPolicy.Upsert:sql",
        "omics/StoredObject.ScanMetadata:sql",
    ]


# ---------------------------------------------------------------------------
# S8: Non-logging store policy enforcement
# ---------------------------------------------------------------------------
def test_pg_s8_non_logging_policy_enforcement(pg_phase_e2_env: dict[str, str]) -> None:
    env = pg_phase_e2_env
    tag = _safe_tag()
    locs = _seed_storage_locations(env, tag)
    subj = f"PAT-{tag}"
    pt_sha = "b" * 64
    ct_sha = "c" * 64
    dk_id = str(uuid.uuid4())

    # no_study_data (RunPod /work) rejects registering study StoredObject rows.
    with pytest.raises(RuntimeError, match="storage_location_forbids_study_data"):
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {locs['work']}, {_sql_lit(f'ST1/{uuid.uuid4()}.fastq.gz')}, {_sql_lit(subj)},
              'fastq', {_sql_lit(pt_sha)}, 1024, {_sql_lit(ct_sha)}, {_sql_lit(dk_id)}::uuid
            )
            """,
            env,
        )

    # container_disk_ephemeral rejects persistent StoredObject rows.
    with pytest.raises(RuntimeError, match="storage_location_ephemeral_scratch_only"):
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {locs['disk']}, {_sql_lit(f'ST1/{uuid.uuid4()}.fastq.gz')}, {_sql_lit(subj)},
              'fastq', {_sql_lit(pt_sha)}, 1024, {_sql_lit(ct_sha)}, {_sql_lit(dk_id)}::uuid
            )
            """,
            env,
        )

    # ciphertext_only (myQNAPcloud) rejects plaintext (missing ciphertext_sha256 or data_key_id).
    with pytest.raises(RuntimeError, match="ciphertext_only_location_requires_s4_encryption"):
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {locs['qnap']}, {_sql_lit(f'ST1/{uuid.uuid4()}.h5')}, {_sql_lit(subj)},
              'h5', {_sql_lit(pt_sha)}, 2048, NULL, NULL
            )
            """,
            env,
        )

    # ciphertext_only accepts S4 ciphertext with both ciphertext_sha256 and data_key_id.
    obj_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {locs['qnap']}, {_sql_lit(f'ST1/{uuid.uuid4()}.h5')}, {_sql_lit(subj)},
              'h5', {_sql_lit(pt_sha)}, 2048, {_sql_lit(ct_sha)}, {_sql_lit(dk_id)}::uuid
            )
            """,
            env,
        )
    )
    assert obj_id > 0


# ---------------------------------------------------------------------------
# S6: Provider access log exact-once ingestion, partner view, and delivery gap
# ---------------------------------------------------------------------------
def test_pg_s6_provider_log_ingest_dedupe_partner_view_and_delivery_gap(
    pg_phase_e2_env: dict[str, str],
) -> None:
    env = pg_phase_e2_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    _uid, tok = _create_admin_session(env, tag=tag, scope_id=scope_id)
    locs = _seed_storage_locations(env, tag)

    # Unlogged location cannot host a ProviderLogSource.
    with pytest.raises(RuntimeError, match="provider_log_source_requires_logged_location"):
        _psql(
            f"""
            SELECT omics_clinical.sp_provider_log_source_upsert(
              {_sql_lit('bad-src-' + tag.lower())}, {locs['work']}, 'b2_access_log', 60
            )
            """,
            env,
        )

    # Isolated log destination is required (must not equal worker endpoint).
    with pytest.raises(RuntimeError, match="provider_log_destination_must_be_isolated_from_worker_endpoint"):
        _psql(
            f"""
            SELECT omics_clinical.sp_provider_log_source_upsert(
              {_sql_lit('bad-dest-' + tag.lower())}, {locs['b2']}, 'b2_access_log', 60,
              'https://s3.us-east-005.backblazeb2.com/goliath-study'
            )
            """,
            env,
        )

    src_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_provider_log_source_upsert(
              {_sql_lit('b2-src-' + tag.lower())}, {locs['b2']}, 'b2_access_log', 30,
              'https://logs.isolated.invalid/b2-access-logs', true, NULL, 'ACTIVE'
            )
            """,
            env,
        )
    )

    key1 = f"STUDY01/{uuid.uuid4()}.fastq.gz"
    key2 = f"STUDY01/{uuid.uuid4()}.h5"
    entries = parse_s3_server_access_log(
        f'owner1 b2-bucket [12/Dec/2026:12:00:00 +0000] 198.51.100.10 '
        f'worker-role-1 REQ1A REST.PUT.OBJECT {key1} "PUT /{key1} HTTP/1.1" 200 - 4096\n'
        f'owner1 b2-bucket [12/Dec/2026:12:02:00 +0000] 198.51.100.11 '
        f'worker-role-1 REQ1B REST.GET.OBJECT {key2} "GET /{key2} HTTP/1.1" 200 - 8192\n'
    )
    payload_json = json.dumps([e.to_ingest_dict() for e in entries])

    # First ingest writes both rows.
    first = _psql(
        f"""
        SELECT ingested_count || ',' || duplicate_count
        FROM omics_clinical.sp_provider_log_ingest(
          {src_id}, {_sql_lit(payload_json)}::jsonb, '2026-12-12T12:05:00Z'::timestamptz
        )
        """,
        env,
    )
    assert first == "2,0"

    # Re-ingesting the same synthetic log batch deduplicates exact-once.
    second = _psql(
        f"""
        SELECT ingested_count || ',' || duplicate_count
        FROM omics_clinical.sp_provider_log_ingest(
          {src_id}, {_sql_lit(payload_json)}::jsonb, '2026-12-12T12:06:00Z'::timestamptz
        )
        """,
        env,
    )
    assert second == "0,2"

    # Partner read-only coded view exposes the 2 coded rows (and no requester column).
    partner_cnt = int(
        _psql(
            f"""
            SELECT count(*) FROM omics_clinical.v_partner_coded_provider_access_log
            WHERE source_code = {_sql_lit('b2-src-' + tag.lower())}
            """,
            env,
        )
    )
    assert partner_cnt == 2

    # Ledger is append-only (DELETE is blocked).
    with pytest.raises(RuntimeError):
        _psql(f"DELETE FROM omics_clinical.provider_access_log WHERE source_id = {src_id}", env)

    # Delivery gap within expected_delay_minutes (30 min) -> no incident.
    no_gap = _psql(
        f"""
        SELECT gap_detected::text || ',' || COALESCE(incident_obj_id::text, 'NULL')
        FROM omics_clinical.sp_provider_log_check_delivery_gap(
          {src_id}, {_sql_lit(tok)}, '2026-12-12T12:20:00Z'::timestamptz
        )
        """,
        env,
    )
    assert no_gap == "false,NULL"

    # Delivery gap beyond expected_delay_minutes (95 min > 30 min) -> opens platform/SecurityIncident.
    gap = _psql(
        f"""
        SELECT gap_detected::text || ',' || delay_minutes::text || ',' || COALESCE(incident_obj_id::text, 'NULL')
        FROM omics_clinical.sp_provider_log_check_delivery_gap(
          {src_id}, {_sql_lit(tok)}, '2026-12-12T13:41:00Z'::timestamptz
        )
        """,
        env,
    )
    g_flag, g_delay, g_inc = gap.split(",")
    assert g_flag == "true"
    assert int(g_delay) > 30
    assert g_inc != "NULL" and int(g_inc) > 0


# ---------------------------------------------------------------------------
# S7 & S8: Reconciliation against storage_access_audit + grants + incident evidence
# ---------------------------------------------------------------------------
def test_pg_s7_reconciliation_unmatched_provider_access_opens_incident_with_evidence(
    pg_phase_e2_env: dict[str, str],
) -> None:
    env = pg_phase_e2_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    _uid, tok = _create_admin_session(env, tag=tag, scope_id=scope_id)
    locs = _seed_storage_locations(env, tag)
    ep_name = f"ep-b2-{tag.lower()}"
    bucket = f"b2-bucket-{tag.lower()}"

    src_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_provider_log_source_upsert(
              {_sql_lit('rec-src-' + tag.lower())}, {locs['b2']}, 'b2_access_log', 60,
              'https://logs.isolated.invalid/rec-logs', false, NULL, 'ACTIVE'
            )
            """,
            env,
        )
    )

    matched_key = f"STUDY01/{uuid.uuid4()}.fastq.gz"
    unmatched_key = f"STUDY01/{uuid.uuid4()}.h5"

    # Worker reports matched_key write + S3 grant issued at 14:00Z (TTL 900s -> expires 14:15Z).
    _psql(
        f"""
        INSERT INTO portal.storage_access_audit (
          actor_kind, scope_id, storage_endpoint_name, provider, operation,
          bucket_or_container, object_key, outcome, recorded_at_utc
        ) VALUES
        ('worker', {scope_id}, {_sql_lit(ep_name)}, 's3_compatible', 'credential_issue',
         {_sql_lit(bucket)}, '*', 'allowed', '2026-12-12T14:00:00Z'::timestamptz),
        ('worker', {scope_id}, {_sql_lit(ep_name)}, 's3_compatible', 'write',
         {_sql_lit(bucket)}, {_sql_lit(matched_key)}, 'allowed', '2026-12-12T14:05:00Z'::timestamptz)
        """,
        env,
    )

    # Provider logs show BOTH the matched write (14:05:10Z) AND an unmatched read after grant expiry (14:30:00Z).
    log_entries = json.dumps(
        [
            {
                "provider_event_id": f"M-{tag}",
                "requester": "worker-lease-ok",
                "operation": "write",
                "object_key": matched_key,
                "accessed_at_utc": "2026-12-12T14:05:10Z",
                "result": "allowed",
                "bytes_transferred": 4096,
            },
            {
                "provider_event_id": f"U-{tag}",
                "requester": "rogue-principal",
                "operation": "read",
                "object_key": unmatched_key,
                "accessed_at_utc": "2026-12-12T14:30:00Z",
                "result": "allowed",
                "bytes_transferred": 9999,
            },
        ]
    )
    _psql(
        f"""
        SELECT * FROM omics_clinical.sp_provider_log_ingest(
          {src_id}, {_sql_lit(log_entries)}::jsonb, '2026-12-12T14:40:00Z'::timestamptz
        )
        """,
        env,
    )

    # Run reconciliation over [14:00Z, 14:45Z] with admin session token -> auto-escalates.
    rec_row = _psql(
        f"""
        SELECT reconciliation_id || ',' || matched_count || ',' || unmatched_provider_count || ',' ||
               expired_grant_access_count || ',' || logged_location_count || ',' ||
               unlogged_location_count || ',' || status || ',' || COALESCE(incident_obj_id::text, 'NULL')
        FROM omics_clinical.sp_storage_reconciliation_run(
          '2026-12-12T14:00:00Z'::timestamptz,
          '2026-12-12T14:45:00Z'::timestamptz,
          300,
          900,
          {_sql_lit(tok)},
          '2026-12-12T14:46:00Z'::timestamptz
        )
        """,
        env,
    )
    rec_id_s, matched_s, unmatched_s, expired_s, logged_s, unlogged_s, status, inc_id_s = rec_row.split(",")
    assert int(matched_s) >= 1
    assert int(unmatched_s) >= 1
    assert int(expired_s) >= 1
    assert int(logged_s) >= 1
    assert int(unlogged_s) >= 3
    assert status == "ESCALATED"
    assert inc_id_s != "NULL" and int(inc_id_s) > 0

    # Verify storage-audit evidence was attached to the platform/SecurityIncident.
    attached_storage_len = int(
        _psql(
            f"""
            SELECT jsonb_array_length(
              COALESCE("Meta".fn_merged_obj_document({int(inc_id_s)}) -> 'AttachedStorageAuditIds', '[]'::jsonb)
            )
            """,
            env,
        )
    )
    assert attached_storage_len >= 1

    # Verify S8 per-location logging status summary lists both logged and unlogged locations with policies.
    loc_summary = _psql(
        f"""
        SELECT location_code || ':' || supports_access_logs::text || ':' || non_logging_policy
        FROM omics_clinical.storage_reconciliation_location
        WHERE reconciliation_id = {int(rec_id_s)}
          AND location_code IN (
            {_sql_lit('b2-logged-' + tag.lower())},
            {_sql_lit('rp-work-' + tag.lower())},
            {_sql_lit('qnap-ct-' + tag.lower())},
            {_sql_lit('rp-disk-' + tag.lower())}
          )
        ORDER BY location_code
        """,
        env,
    ).splitlines()
    assert loc_summary == sorted(
        [
            f"b2-logged-{tag.lower()}:true:provider_logged",
            f"rp-work-{tag.lower()}:false:no_study_data",
            f"qnap-ct-{tag.lower()}:false:ciphertext_only",
            f"rp-disk-{tag.lower()}:false:container_disk_ephemeral",
        ]
    )


# ---------------------------------------------------------------------------
# S9: Tier-2 content scan (StoredObject.ScanMetadata & ResultsIntake.Rescan)
# ---------------------------------------------------------------------------
def test_pg_s9_content_scan_detects_planted_phi_and_opens_incident(
    pg_phase_e2_env: dict[str, str],
) -> None:
    env = pg_phase_e2_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    _uid, tok = _create_admin_session(env, tag=tag, scope_id=scope_id)
    locs = _seed_storage_locations(env, tag)

    # Plant a personal name + full date in portal.storage_access_audit.object_key!
    _psql(
        f"""
        INSERT INTO portal.storage_access_audit (
          actor_kind, scope_id, storage_endpoint_name, provider, operation,
          bucket_or_container, object_key, outcome, recorded_at_utc
        ) VALUES (
          'worker', {scope_id}, {_sql_lit('ep-b2-' + tag.lower())}, 's3_compatible', 'write',
          {_sql_lit('b2-bucket-' + tag.lower())}, 'STUDY01/Jane_Doe_1982-05-14.fastq.gz',
          'allowed', now()
        )
        """,
        env,
    )

    scan_out = _psql(
        f"""
        SELECT hit_count::text || '|' || array_to_string(rule_hits, ',') || '|' || COALESCE(incident_obj_id::text, 'NULL')
        FROM omics_clinical.sp_stored_object_scan_metadata(
          {_sql_lit(tok)},
          NULL,
          '{{"content-sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "patient_name": "John Smith"}}'::jsonb,
          'file=ST1/ok\ndob=1979-11-23\n',
          'worker log line ok\n',
          now() - interval '1 hour',
          true,
          now()
        )
        """,
        env,
    )
    hits_s, rules_s, inc_id_s = scan_out.split("|")
    assert int(hits_s) >= 3
    rules = set(rules_s.split(","))
    assert "phi_full_date" in rules
    assert "phi_personal_name" in rules
    assert "disallowed_provider_metadata_key" in rules
    assert inc_id_s != "NULL" and int(inc_id_s) > 0

    # Plant a name & full date in omics_clinical.results_clinical_record -> ResultsIntake.Rescan finds it.
    disease_id = int(
        _psql(
            f"""
            INSERT INTO portal."Diseases" ("Name")
            VALUES ({_sql_lit('E2 Disease ' + tag)})
            RETURNING "ID"
            """,
            env,
        )
    )
    ledger_id = int(
        _psql(
            f"""
            INSERT INTO omics_clinical.results_intake_ledger (
              study_id, disease_id, batch_ref, decision, row_count, accepted_count, refused_count
            ) VALUES (
              9901, {disease_id}, {_sql_lit('B-' + tag)}, 'accepted', 1, 1, 0
            )
            RETURNING id
            """,
            env,
        )
    )
    _psql(
        f"""
        INSERT INTO omics_clinical.results_clinical_record (
          study_id, disease_id, subject_code, sample_code,
          collection_year, age_at_collection, state_or_region, sex,
          contracted_values, intake_ledger_id
        ) VALUES (
          9901, {disease_id}, {_sql_lit('PAT-' + tag)}, {_sql_lit('SMP-' + tag)},
          2025, 55, 'CA', 'F',
          '{{"cohort_note": "Robert Miller visited 2025-03-19"}}'::jsonb,
          {ledger_id}
        )
        """,
        env,
    )

    rescan_out = _psql(
        f"""
        SELECT scanned_rows::text || '|' || hit_count::text || '|' || array_to_string(rule_hits, ',') || '|' || COALESCE(incident_obj_id::text, 'NULL')
        FROM omics_clinical.sp_results_intake_rescan({_sql_lit(tok)}, 9901, now())
        """,
        env,
    )
    scanned_s, r_hits_s, r_rules_s, r_inc_s = rescan_out.split("|")
    assert int(scanned_s) >= 1
    assert int(r_hits_s) >= 1
    assert "phi_full_date" in r_rules_s or "phi_personal_name" in r_rules_s
    assert r_inc_s != "NULL" and int(r_inc_s) > 0


# ---------------------------------------------------------------------------
# S10: Retention expiry, LegalHold, object-lock deferral, and ShredSubject
# ---------------------------------------------------------------------------
def test_pg_s10_retention_legal_hold_lock_deferral_and_shred_subject(
    pg_phase_e2_env: dict[str, str],
) -> None:
    env = pg_phase_e2_env
    tag = _safe_tag()
    scope_id = _create_scope(env, tag)
    _uid, tok = _create_admin_session(env, tag=tag, scope_id=scope_id)
    locs = _seed_storage_locations(env, tag)
    ep_name = f"ep-b2-{tag.lower()}"

    src_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_provider_log_source_upsert(
              {_sql_lit('ret-src-' + tag.lower())}, {locs['b2']}, 'b2_access_log', 60,
              'https://logs.isolated.invalid/ret-logs', false, NULL, 'ACTIVE'
            )
            """,
            env,
        )
    )

    # Create retention policies: fastq = 30 days (no hold), h5 = 30 days (legal_hold = true).
    pol_fastq = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_retention_policy_upsert(
              {_sql_lit('pol-fq-' + tag.lower())}, 'fastq', {locs['b2']}, 30, false, NULL, 'ACTIVE'
            )
            """,
            env,
        )
    )
    pol_h5 = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_retention_policy_upsert(
              {_sql_lit('pol-h5-' + tag.lower())}, 'h5', {locs['b2']}, 30, true, 'Active litigation hold', 'ACTIVE'
            )
            """,
            env,
        )
    )

    subj_ret = f"PAT-R{tag}"
    subj_shred = f"PAT-S{tag}"
    pt_sha = "d" * 64
    ct_sha = "e" * 64

    # 1. Expired unlocked fastq -> should be deleted by PurgeExpired.
    obj_expired = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {locs['b2']}, {_sql_lit(f'ST1/{uuid.uuid4()}.fastq.gz')}, {_sql_lit(subj_ret)},
              'fastq', {_sql_lit(pt_sha)}, 1024, {_sql_lit(ct_sha)}, {_sql_lit(str(uuid.uuid4()))}::uuid,
              NULL, 'NONE'
            )
            """,
            env,
        )
    )
    # 2. Expired locked fastq (locked until +45 days from now) -> should be deferred, then deleted after lock expiry.
    obj_locked = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {locs['b2']}, {_sql_lit(f'ST1/{uuid.uuid4()}.fastq.gz')}, {_sql_lit(subj_ret)},
              'fastq', {_sql_lit(pt_sha)}, 1024, {_sql_lit(ct_sha)}, {_sql_lit(str(uuid.uuid4()))}::uuid,
              now() + interval '45 days', 'COMPLIANCE'
            )
            """,
            env,
        )
    )
    # 3. Expired h5 under LegalHold -> must NOT be deleted.
    obj_hold = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {locs['b2']}, {_sql_lit(f'ST1/{uuid.uuid4()}.h5')}, {_sql_lit(subj_ret)},
              'h5', {_sql_lit(pt_sha)}, 2048, {_sql_lit(ct_sha)}, {_sql_lit(str(uuid.uuid4()))}::uuid,
              NULL, 'NONE'
            )
            """,
            env,
        )
    )

    # Run PurgeExpired at now() + 35 days (past 30-day retention, before 45-day lock).
    purge_1 = _psql(
        f"""
        SELECT deleted_count || ',' || deferred_locked_count || ',' || skipped_legal_hold_count || ',' || executed_deferred_count
        FROM omics_clinical.sp_storage_retention_purge_expired(NULL, now() + interval '35 days', NULL)
        """,
        env,
    )
    d1, def1, hold1, ex1 = [int(x) for x in purge_1.split(",")]
    assert d1 >= 1
    assert def1 >= 1
    assert hold1 >= 1
    assert ex1 == 0

    assert _psql(f"SELECT status FROM omics_clinical.stored_object WHERE id = {obj_expired}", env) == "DELETED"
    assert _psql(f"SELECT status FROM omics_clinical.stored_object WHERE id = {obj_locked}", env) == "ACTIVE"
    assert _psql(f"SELECT status FROM omics_clinical.stored_object WHERE id = {obj_hold}", env) == "ACTIVE"
    assert (
        _psql(
            f"SELECT status FROM omics_clinical.stored_object_deferred_deletion WHERE stored_object_id = {obj_locked}",
            env,
        )
        == "PENDING_LOCK_EXPIRY"
    )

    # Run PurgeExpired at now() + 50 days (after 45-day lock expires) -> deferred object is now deleted!
    purge_2 = _psql(
        f"""
        SELECT executed_deferred_count
        FROM omics_clinical.sp_storage_retention_purge_expired({pol_fastq}, now() + interval '50 days', NULL)
        """,
        env,
    )
    assert int(purge_2) >= 1
    assert _psql(f"SELECT status FROM omics_clinical.stored_object WHERE id = {obj_locked}", env) == "DELETED"
    assert (
        _psql(
            f"SELECT status FROM omics_clinical.stored_object_deferred_deletion WHERE stored_object_id = {obj_locked}",
            env,
        )
        == "EXECUTED"
    )

    # 4. ShredSubject: seed an S4 portal.data_key + unlocked & locked objects for subj_shred.
    shred_dk = str(uuid.uuid4())
    _psql(
        f"""
        INSERT INTO portal.data_key (
          data_key_id, scope_id, purpose, subject_ref, provider_kind, provider_ref, kek_version, wrapped_key_b64, status
        ) VALUES (
          {_sql_lit(shred_dk)}, {scope_id}, 'storage_object', {_sql_lit(subj_shred)},
          'openbao', 'transit/keys/omics-test', 'openbao-v1', 'dGVzdC13cmFwcGVkLWRlaw==', 'ACTIVE'
        )
        """,
        env,
    )
    shred_key_unlocked = f"STUDY01/{uuid.uuid4()}.fastq.gz"
    shred_key_locked = f"STUDY01/{uuid.uuid4()}.fastq.gz"
    obj_shred_unlocked = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {locs['b2']}, {_sql_lit(shred_key_unlocked)}, {_sql_lit(subj_shred)},
              'fastq', {_sql_lit(pt_sha)}, 512, {_sql_lit(ct_sha)}, {_sql_lit(shred_dk)}::uuid,
              NULL, 'NONE'
            )
            """,
            env,
        )
    )
    obj_shred_locked = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {locs['b2']}, {_sql_lit(shred_key_locked)}, {_sql_lit(subj_shred)},
              'fastq', {_sql_lit(pt_sha)}, 512, {_sql_lit(ct_sha)}, {_sql_lit(shred_dk)}::uuid,
              now() + interval '60 days', 'COMPLIANCE'
            )
            """,
            env,
        )
    )

    # ShredSubject refuses if subject has an object under LegalHold (subj_ret has obj_hold under pol_h5).
    with pytest.raises(RuntimeError, match="cannot_shred_subject_under_legal_hold"):
        _psql(
            f"""
            SELECT * FROM omics_clinical.sp_storage_retention_shred_subject(
              {_sql_lit(tok)}, {_sql_lit(subj_ret)}, 'test hold block', now()
            )
            """,
            env,
        )

    # Release legal hold on pol_h5? Not needed for subj_shred which has only fastq objects (no hold).
    shred_ts = "2026-12-12T16:00:00Z"
    shred_out = _psql(
        f"""
        SELECT deleted_object_count || ',' || deferred_locked_count || ',' || shredded_key_count
        FROM omics_clinical.sp_storage_retention_shred_subject(
          {_sql_lit(tok)}, {_sql_lit(subj_shred)}, 'consent withdrawal', { _sql_lit(shred_ts) }::timestamptz
        )
        """,
        env,
    )
    s_del, s_def, s_keys = [int(x) for x in shred_out.split(",")]
    assert s_del == 1
    assert s_def == 1
    assert s_keys == 1

    # Verify S4 data key is DESTROYED and wrapped_key_b64 is NULL (locked object is now undecryptable).
    dk_state = _psql(
        f"SELECT status || ',' || (wrapped_key_b64 IS NULL)::text FROM portal.data_key WHERE data_key_id = {_sql_lit(shred_dk)}",
        env,
    )
    assert dk_state == "DESTROYED,true"
    assert _psql(f"SELECT status FROM omics_clinical.stored_object WHERE id = {obj_shred_unlocked}", env) == "DELETED"
    assert (
        _psql(
            f"SELECT status FROM omics_clinical.stored_object_deferred_deletion WHERE stored_object_id = {obj_shred_locked}",
            env,
        )
        == "PENDING_LOCK_EXPIRY"
    )

    # Ingest matching provider 'delete' log for shred_key_unlocked and verify S7 reconciles it cleanly!
    del_log = json.dumps(
        [
            {
                "provider_event_id": f"DEL-{tag}",
                "requester": "retention-job",
                "operation": "delete",
                "object_key": shred_key_unlocked,
                "accessed_at_utc": "2026-12-12T16:00:05Z",
                "result": "allowed",
            }
        ]
    )
    _psql(
        f"""
        SELECT * FROM omics_clinical.sp_provider_log_ingest(
          {src_id}, {_sql_lit(del_log)}::jsonb, '2026-12-12T16:01:00Z'::timestamptz
        )
        """,
        env,
    )
    # Confirm delete audit row exists for the shredded object and matches the provider delete log.
    matched_del = int(
        _psql(
            f"""
            SELECT count(*)
            FROM omics_clinical.provider_access_log pal
            JOIN portal.storage_access_audit a
              ON a.storage_endpoint_name = {_sql_lit(ep_name)}
             AND a.object_key = pal.object_key
             AND a.operation = 'delete'
            WHERE pal.source_id = {src_id}
              AND pal.object_key = {_sql_lit(shred_key_unlocked)}
              AND pal.operation = 'delete'
            """,
            env,
        )
    )
    assert matched_del == 1

    # Verify all hash-chained ledgers remain intact.
    assert _psql("SELECT count(*) FROM portal.fn_ledger_verify_all()", env) == "0"
    assert pol_h5 > 0
