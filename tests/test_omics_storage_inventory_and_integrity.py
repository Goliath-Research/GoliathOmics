"""HIPAA Phase E-1 tests for S1 (Storage inventory Meta), S5 (StoredObject integrity & lock),
S3 (worker template/env/image secret scan), and S4 (G3 lease-bound storage_object data keys).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import uuid
from pathlib import Path
from shutil import which

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
LEGACY_SQL_DIR = REPO_ROOT / "workflow_engine" / "sql_pg"

_FORBIDDEN_WORKER_SECRET_KEYS: tuple[str, ...] = (
    "B2_ACCESS_KEY_ID",
    "B2_SECRET_ACCESS_KEY",
    "LONGTERM_ACCESS_KEY_ID",
    "LONGTERM_SECRET_ACCESS_KEY",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AZURE_STORAGE_KEY",
    "AZURE_STORAGE_CONNECTION_STRING",
    "AZURE_SAS_TOKEN",
    "S3_SECRET_ACCESS_KEY",
    "GH_TOKEN",
    "CURSOR_API_KEY",
)


def _safe_tag() -> str:
    """Letter-rich unique tag that can never form a 6-digit O22 MRN run."""
    parts = [uuid.uuid4().hex[:3], uuid.uuid4().hex[:3]]
    return f"E1A{parts[0]}B{parts[1]}".upper()


def _sql_lit(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _load_upsert_module():
    path = REPO_ROOT / "deploy" / "runpod" / "upsert_worker_template.py"
    spec = importlib.util.spec_from_file_location("upsert_worker_template", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# S3: Static & programmatic scan — no long-lived storage secrets or dev tokens
#     in worker template, deploy target profiles, worker scripts, or Dockerfiles.
# ---------------------------------------------------------------------------
def test_s3_worker_template_deploy_profiles_and_images_have_no_forbidden_secrets() -> None:
    mod = _load_upsert_module()
    body = mod.planned_body()
    env_keys = set(body["env"].keys())
    leaked = env_keys.intersection(_FORBIDDEN_WORKER_SECRET_KEYS)
    assert leaked == set(), f"Forbidden secrets present in RunPod template env: {sorted(leaked)}"

    # Confirm the template's own guard enumerates storage secrets, GH_TOKEN, and CURSOR_API_KEY.
    assert "B2_SECRET_ACCESS_KEY" in mod.FORBIDDEN_WORKER_ENV_KEYS
    assert "LONGTERM_SECRET_ACCESS_KEY" in mod.FORBIDDEN_WORKER_ENV_KEYS
    assert "GH_TOKEN" in mod.FORBIDDEN_WORKER_ENV_KEYS
    assert "CURSOR_API_KEY" in mod.FORBIDDEN_WORKER_ENV_KEYS
    assert not mod.FORBIDDEN_WORKER_ENV_KEYS.intersection(mod.ENV.keys())

    # Deploy target profiles must reference omics/StorageLocation, never raw storage keys.
    target_files = sorted((REPO_ROOT / "deploy" / "targets").glob("*.json"))
    assert target_files, "Expected deploy/targets/*.json files"
    raw_secret_fields = {
        "access_key_id",
        "secret_access_key",
        "account_key",
        "sas_token",
        "connection_string",
    }
    for tf in target_files:
        if tf.name == "target.schema.json":
            continue
        doc = json.loads(tf.read_text(encoding="utf-8"))
        storage = doc.get("storage") or {}
        for slot_name, slot in storage.items():
            if not isinstance(slot, dict):
                continue
            bad = raw_secret_fields.intersection(slot.keys())
            assert not bad, f"{tf.name} storage.{slot_name} carries raw secret fields: {sorted(bad)}"
            assert slot.get("storage_location_ref"), (
                f"{tf.name} storage.{slot_name} must reference omics/StorageLocation via storage_location_ref"
            )
            assert slot.get("auth_mode") in {"credential_ref", "workload_identity"}, (
                f"{tf.name} storage.{slot_name} auth_mode must be credential_ref or workload_identity"
            )

    # Worker Dockerfiles under deploy/ must never bake storage secrets or dev tokens.
    for df in sorted((REPO_ROOT / "deploy").rglob("Dockerfile*")):
        txt = df.read_text(encoding="utf-8")
        for key in _FORBIDDEN_WORKER_SECRET_KEYS:
            assert not re.search(rf"^\s*(ENV|ARG)\s+{re.escape(key)}\b", txt, flags=re.MULTILINE), (
                f"{df} declares forbidden secret {key}"
            )

    # scripts/deploy_target.sh must not emit storage secrets into worker.env.
    deploy_sh = (REPO_ROOT / "scripts" / "deploy_target.sh").read_text(encoding="utf-8")
    for key in _FORBIDDEN_WORKER_SECRET_KEYS:
        assert f"{key}=" not in deploy_sh, f"scripts/deploy_target.sh writes forbidden {key}="

    # scripts/start_shared_worker.sh must not export storage keys or dev tokens.
    start_sh = (REPO_ROOT / "scripts" / "start_shared_worker.sh").read_text(encoding="utf-8")
    for key in (
        "B2_ACCESS_KEY_ID=",
        "B2_SECRET_ACCESS_KEY=",
        "LONGTERM_ACCESS_KEY_ID=",
        "LONGTERM_SECRET_ACCESS_KEY=",
        "GH_TOKEN=",
        "CURSOR_API_KEY=",
    ):
        assert key not in start_sh, f"scripts/start_shared_worker.sh contains forbidden assignment {key}"


# ---------------------------------------------------------------------------
# PostgreSQL fixture for S1, S5, and S4/G3 integration tests
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def pg_phase_e1_env():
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
        VALUES (
          -{uid}, {uid}, {role_id}, {scope_id}, true, NULL, true
        )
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


# ---------------------------------------------------------------------------
# S1: Storage inventory as Meta + Tier-1 BAA enforcement
# ---------------------------------------------------------------------------
def test_pg_s1_meta_classes_and_methods_registered(pg_phase_e1_env: dict[str, str]) -> None:
    env = pg_phase_e1_env
    classes = _psql(
        """
        SELECT "Name" || ':' || "AuditReads"::text
        FROM "Meta"."Classes"
        WHERE "Name" IN ('omics/StorageVendor', 'omics/StorageLocation', 'omics/StoredObject')
        ORDER BY "Name"
        """,
        env,
    ).splitlines()
    assert classes == [
        "omics/StorageLocation:false",
        "omics/StorageVendor:false",
        "omics/StoredObject:true",
    ]

    methods = _psql(
        """
        SELECT c."Name" || '.' || m."Name" || ':' || m."ImplKind"
        FROM "Meta"."Methods" m
        JOIN "Meta"."Classes" c ON c."ID" = m."ClassID"
        WHERE c."Name" IN ('omics/StorageVendor', 'omics/StorageLocation', 'omics/StoredObject')
        ORDER BY c."Name", m."Name"
        """,
        env,
    ).splitlines()
    assert methods == [
        "omics/StorageLocation.SetNonLoggingPolicy:sql",
        "omics/StorageLocation.Upsert:sql",
        "omics/StorageVendor.Upsert:sql",
        "omics/StoredObject.Delete:sql",
        "omics/StoredObject.Register:sql",
        "omics/StoredObject.ScanMetadata:sql",
        "omics/StoredObject.Verify:sql",
    ]


def test_pg_s1_all_section_1_3_stores_and_tier1_baa_constraint(
    pg_phase_e1_env: dict[str, str],
) -> None:
    env = pg_phase_e1_env
    tag = _safe_tag()
    sha_baa = "a" * 64

    # Signed BAA requires evidence_document_sha256.
    with pytest.raises(RuntimeError, match="signed_baa_requires_evidence_document_sha256"):
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_vendor_upsert(
              {_sql_lit('bad-signed-' + tag)}, 'Bad Signed', 'signed', now(), NULL, 'missing sha'
            )
            """,
            env,
        )

    # Create a cfg.credential row to reference from Tier-1 StorageLocations.
    cred_id = int(
        _psql(
            f"""
            INSERT INTO cfg.credential (name, version, status, content_hash, provider, auth_mode, secret_json)
            VALUES (
              {_sql_lit('cred-e1-' + tag)}, '1', 'published', {_sql_lit('c' * 64)},
              's3', 'credential_ref',
              '{{"endpoint": "https://s3.us-east-005.backblazeb2.com"}}'::jsonb
            )
            RETURNING id
            """,
            env,
        )
    )

    # Represent EVERY store from section 1.3 of docs/security/hipaa-compliance-plan.md.
    vendors = [
        (f"backblaze-b2-{tag}", "Backblaze B2", "signed", sha_baa),
        (f"runpod-{tag}", "RunPod", "unavailable", None),
        (f"qnap-{tag}", "myQNAPcloud", "unverified", None),
        (f"partner-aws-{tag}", "Partner S3", "available_conditional", None),
        (f"partner-azure-{tag}", "Partner Azure", "available_not_signed", None),
        (f"neon-{tag}", "Neon PostgreSQL", "signed", sha_baa),
        (f"vultr-{tag}", "Vultr", "signed", sha_baa),
    ]
    vendor_ids: dict[str, int] = {}
    for code, name, baa_status, ev_sha in vendors:
        ev_sql = _sql_lit(ev_sha) if ev_sha else "NULL"
        row = _psql(
            f"""
            SELECT omics_clinical.sp_storage_vendor_upsert(
              {_sql_lit(code)}, {_sql_lit(name)}, {_sql_lit(baa_status)}, now(), {ev_sql}, 'section 1.3'
            )
            """,
            env,
        )
        vendor_ids[code] = int(row)

    # Tier-1 location WITHOUT signed BAA MUST be rejected for every non-signed status!
    for non_signed_vendor in (
        f"runpod-{tag}",
        f"qnap-{tag}",
        f"partner-aws-{tag}",
        f"partner-azure-{tag}",
    ):
        with pytest.raises(RuntimeError, match="tier1_storage_location_requires_signed_baa"):
            _psql(
                f"""
                SELECT omics_clinical.sp_storage_location_upsert(
                  {_sql_lit('bad-t1-' + non_signed_vendor)},
                  'Rejected Tier-1',
                  {vendor_ids[non_signed_vendor]},
                  's3_compatible',
                  1::smallint,
                  'https://example.storage.invalid/bucket',
                  'bucket', 'us-east-1',
                  {cred_id}, NULL, NULL,
                  true, true, true, now(), 'ACTIVE'
                )
                """,
                env,
            )

        # Direct SQL INSERT bypass attempt is also blocked by DB trigger!
        with pytest.raises(RuntimeError, match="tier1_storage_location_requires_signed_baa"):
            _psql(
                f"""
                INSERT INTO omics_clinical.storage_location (
                  location_code, display_name, vendor_id, kind, tier, endpoint, credential_id
                )
                VALUES (
                  {_sql_lit('raw-t1-' + non_signed_vendor)}, 'Bypass Attempt',
                  {vendor_ids[non_signed_vendor]}, 's3_compatible', 1,
                  'https://example.storage.invalid/raw', {cred_id}
                )
                """,
                env,
            )

    # Plaintext http:// endpoint on cloud storage is rejected.
    with pytest.raises(RuntimeError, match="ck_storage_location_https_endpoint"):
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_location_upsert(
              {_sql_lit('bad-http-' + tag)}, 'Plaintext HTTP',
              {vendor_ids[f'backblaze-b2-{tag}']}, 's3_compatible', 1::smallint,
              'http://s3.us-east-005.backblazeb2.com', 'bucket', 'us-east-005',
              {cred_id}, NULL, NULL,
              true, true, true, now(), 'ACTIVE'
            )
            """,
            env,
        )

    # Save valid locations representing every store in section 1.3.
    locations = [
        # Backblaze B2 (Tier-1 signed BAA, S3-compatible, Object Lock + scoped creds + logs)
        (f"b2-new-{tag}", "Backblaze B2 New Data", f"backblaze-b2-{tag}", "s3_compatible", 1,
         "https://s3.us-east-005.backblazeb2.com/goliath-new", str(cred_id), "true", "true", "true"),
        (f"b2-longterm-{tag}", "Backblaze B2 Long-Term", f"backblaze-b2-{tag}", "s3_compatible", 1,
         "https://s3.us-east-005.backblazeb2.com/goliath-longterm", str(cred_id), "true", "true", "true"),
        # RunPod global /work network volume (Tier-2, no BAA)
        (f"runpod-work-{tag}", "RunPod /work Volume", f"runpod-{tag}", "network_volume", 2,
         "mount:///work", "NULL", "false", "false", "false"),
        # RunPod local container disk (Tier-2, ephemeral)
        (f"runpod-disk-{tag}", "RunPod Local Scratch", f"runpod-{tag}", "container_disk", 2,
         "local:///tmp/goliath-scratch", "NULL", "false", "false", "false"),
        # myQNAPcloud (Tier-2 until decommissioned / BAA verified)
        (f"qnap-legacy-{tag}", "myQNAPcloud Legacy", f"qnap-{tag}", "s3_compatible", 2,
         "https://s3.myqnapcloud.example/legacy", "NULL", "false", "false", "false"),
        # Customer S3 & Azure partner storage (Option 1 partner-owned)
        (f"partner-s3-{tag}", "Partner S3 Bucket", f"partner-aws-{tag}", "partner_storage", 2,
         "https://s3.us-west-2.amazonaws.com/partner-cohort", "NULL", "true", "true", "true"),
        (f"partner-az-{tag}", "Partner Azure Blob", f"partner-azure-{tag}", "azure_blob", 2,
         "https://partnercohort.blob.core.windows.net/fastq", "NULL", "true", "true", "true"),
        # Neon PostgreSQL (Tier-1 signed BAA)
        (f"neon-pg-{tag}", "Neon Managed Postgres", f"neon-{tag}", "s3_compatible", 1,
         "https://ep-goliath.neon.tech", str(cred_id), "true", "false", "true"),
        # Vultr Gateway (Tier-1 signed BAA)
        (f"vultr-gw-{tag}", "Vultr Gateway Host", f"vultr-{tag}", "container_disk", 1,
         "https://api.goliath.vultr.example", str(cred_id), "true", "false", "true"),
    ]
    for code, name, vcode, kind, tier, ep, cid_sql, logs, lock, scoped in locations:
        loc_id = int(
            _psql(
                f"""
                SELECT omics_clinical.sp_storage_location_upsert(
                  {_sql_lit(code)}, {_sql_lit(name)}, {vendor_ids[vcode]},
                  {_sql_lit(kind)}, {tier}::smallint, {_sql_lit(ep)},
                  'bucket', 'us-east-005', {cid_sql}, NULL, NULL,
                  {logs}, {lock}, {scoped}, now(), 'ACTIVE'
                )
                """,
                env,
            )
        )
        assert loc_id > 0

    # Downgrading a signed vendor referenced by a Tier-1 location MUST be rejected!
    with pytest.raises(RuntimeError, match="tier1_storage_location_requires_signed_baa"):
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_vendor_upsert(
              {_sql_lit('backblaze-b2-' + tag)}, 'Backblaze B2', 'unavailable', now(), NULL, 'downgrade'
            )
            """,
            env,
        )


# ---------------------------------------------------------------------------
# S5: omics/StoredObject Register, Verify (opens platform/SecurityIncident on
#     tamper), Delete (refuses while locked), and append-only ledger integrity
# ---------------------------------------------------------------------------
def test_pg_s5_stored_object_register_verify_incident_and_lock_delete(
    pg_phase_e1_env: dict[str, str],
) -> None:
    env = pg_phase_e1_env
    tag = _safe_tag()

    org_row = _psql(f"SELECT * FROM portal.sp_organization_create({_sql_lit('Org-' + tag)})", env)
    _org_id, scope_id_str = org_row.split("|")
    scope_id = int(scope_id_str)
    uid, admin_tok = _create_admin_session(env, tag=tag, scope_id=scope_id)

    vendor_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_vendor_upsert(
              {_sql_lit('v-s5-' + tag)}, 'S5 B2', 'signed', now(), {_sql_lit('b' * 64)}, ''
            )
            """,
            env,
        )
    )
    loc_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_storage_location_upsert(
              {_sql_lit('loc-s5-' + tag)}, 'S5 Bucket', {vendor_id}, 's3_compatible', 1::smallint,
              'https://s3.us-east-005.backblazeb2.com/s5', 's5', 'us-east-005',
              NULL, NULL, NULL, true, true, true, now(), 'ACTIVE'
            )
            """,
            env,
        )
    )

    obj_uuid = str(uuid.uuid4())
    obj_key = f"STU1/{obj_uuid}.fastq.gz"
    pt_sha = "1" * 64
    ct_sha = "2" * 64
    dk_id = str(uuid.uuid4())

    # BAM file kind is rejected.
    with pytest.raises(RuntimeError, match="BAM"):
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {loc_id}, {_sql_lit(f'STU1/{uuid.uuid4()}.bam')}, 'SUBJ-AB1C', 'bam',
              {_sql_lit(pt_sha)}, 1024, {_sql_lit(ct_sha)}, {_sql_lit(dk_id)}::uuid,
              now() + interval '30 days', 'COMPLIANCE', {uid}
            )
            """,
            env,
        )

    # Non-UUID key is rejected.
    with pytest.raises(RuntimeError, match="stored_object_object_key_check"):
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {loc_id}, 'STU1/patient_name.fastq.gz', 'SUBJ-AB1C', 'fastq',
              {_sql_lit(pt_sha)}, 1024, {_sql_lit(ct_sha)}, {_sql_lit(dk_id)}::uuid,
              now() + interval '30 days', 'COMPLIANCE', {uid}
            )
            """,
            env,
        )

    # Valid registration succeeds.
    so_id = int(
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_register(
              {loc_id}, {_sql_lit(obj_key)}, 'SUBJ-AB1C', 'fastq',
              {_sql_lit(pt_sha)}, 4096, {_sql_lit(ct_sha)}, {_sql_lit(dk_id)}::uuid,
              now() + interval '30 days', 'COMPLIANCE', {uid}
            )
            """,
            env,
        )
    )
    assert so_id > 0

    # Verify with matching ciphertext SHA-256 and size -> VERIFIED, no incident.
    ok_row = _psql(
        f"""
        SELECT verified, status, COALESCE(incident_obj_id::text, '')
        FROM omics_clinical.sp_stored_object_verify(
          {so_id}, NULL, {_sql_lit(ct_sha)}, 4096, {_sql_lit(admin_tok)}, {uid}
        )
        """,
        env,
    )
    verified, st_after_ok, inc_ok = ok_row.split("|")
    assert verified == "t"
    assert st_after_ok == "VERIFIED"
    assert inc_ok == ""

    # Delete MUST be refused while object lock retention has not expired!
    with pytest.raises(RuntimeError, match="stored_object_locked_until_retention_expiry"):
        _psql(
            f"""
            SELECT omics_clinical.sp_stored_object_delete(
              {so_id}, {uid}, 'premature delete attempt'
            )
            """,
            env,
        )

    # Verify with modified/tampered ciphertext SHA-256 -> FAILS and opens platform/SecurityIncident!
    bad_row = _psql(
        f"""
        SELECT verified, status, COALESCE(incident_obj_id::text, '')
        FROM omics_clinical.sp_stored_object_verify(
          {so_id}, NULL, {_sql_lit('f' * 64)}, 4096, {_sql_lit(admin_tok)}, {uid}
        )
        """,
        env,
    )
    verified_bad, st_after_bad, inc_id_str = bad_row.split("|")
    assert verified_bad == "f"
    assert st_after_bad == "CORRUPTED"
    assert inc_id_str != ""
    inc_obj_id = int(inc_id_str)

    # Confirm the opened incident is a real platform/SecurityIncident Meta object.
    inc_class = _psql(
        f"""
        SELECT c."Name"
        FROM "Meta"."Objs" o
        JOIN "Meta"."Classes" c ON c."ID" = o."ClassID"
        WHERE o."ID" = {inc_obj_id}
        """,
        env,
    )
    assert inc_class == "platform/SecurityIncident"

    # Once retention lock has expired, Delete succeeds and marks DELETED.
    _psql(
        f"""
        UPDATE omics_clinical.stored_object
        SET locked_until_utc = now() - interval '1 minute'
        WHERE id = {so_id}
        """,
        env,
    )
    _psql(
        f"""
        SELECT omics_clinical.sp_stored_object_delete(
          {so_id}, {uid}, 'post-retention disposal'
        )
        """,
        env,
    )
    status_after_del = _psql(
        f"SELECT status FROM omics_clinical.stored_object WHERE id = {so_id}", env
    )
    assert status_after_del == "DELETED"

    # Hash-chained audit ledger (including omics_clinical.stored_object_event) must have 0 broken rows.
    broken = _psql("SELECT count(*) FROM portal.fn_ledger_verify_all()", env)
    assert broken == "0"


# ---------------------------------------------------------------------------
# S4 + GoliathApp G3: Lease-bound storage_object data key release & shredding
# ---------------------------------------------------------------------------
def test_pg_s4_g3_lease_bound_storage_data_key_and_shred(
    pg_phase_e1_env: dict[str, str],
) -> None:
    env = pg_phase_e1_env
    tag = _safe_tag()

    org_row = _psql(f"SELECT * FROM portal.sp_organization_create({_sql_lit('OrgG3-' + tag)})", env)
    _org_id, scope_id_str = org_row.split("|")
    scope_id = int(scope_id_str)
    _uid, admin_tok = _create_admin_session(env, tag=f"g3-{tag}", scope_id=scope_id)

    ep_name = f"goliath-b2-{tag.lower()}"
    obj_key = f"STU1/{uuid.uuid4()}.fastq.gz"
    other_obj_key = f"STU1/{uuid.uuid4()}.fastq.gz"
    subject_code = f"SUBJ-{tag}"
    client_ip = "198.51.100.42"
    id_tok = f"worker-id-tok-{tag}"

    # Create active cluster + worker + bound identity token and open worker session.
    cluster_id = int(
        _psql(
            f"""
            INSERT INTO wf.cluster (cluster_key, name, status)
            VALUES ({_sql_lit('cl-' + tag.lower())}, {_sql_lit('Cluster ' + tag)}, 'ACTIVE')
            RETURNING id
            """,
            env,
        )
    )
    worker_id = int(
        _psql(
            f"""
            INSERT INTO wf.worker (cluster_id, external_worker_key, status)
            VALUES ({cluster_id}, {_sql_lit('wk-' + tag.lower())}, 'REGISTERED')
            RETURNING id
            """,
            env,
        )
    )
    _psql(
        f"""
        INSERT INTO wf.worker_token (worker_id, token_hash, status, bound_client_ip)
        VALUES ({worker_id}, wf.wf_sha256_text({_sql_lit(id_tok)}), 'ACTIVE', {_sql_lit(client_ip)})
        """,
        env,
    )
    worker_sess_tok = _psql(
        f"""
        SELECT session_token FROM wf.sp_worker_open_session({_sql_lit(id_tok)}, {_sql_lit(client_ip)})
        """,
        env,
    ).strip()
    assert worker_sess_tok

    # Create published cfg.storage_endpoint scoped to STU1/.
    _psql(
        f"""
        INSERT INTO cfg.storage_endpoint (name, version, status, content_hash, provider, location_json)
        VALUES (
          {_sql_lit(ep_name)},
          '1',
          'published',
          {_sql_lit('d' * 64)},
          's3',
          '{{"bucket": "goliath-omics", "prefix": "STU1/"}}'::jsonb
        )
        """,
        env,
    )

    # Create workflow def + version + node + instance + node_execution referencing ep_name + active lease.
    def_id = int(
        _psql(
            f"""
            INSERT INTO wf.workflow_def (name, description)
            VALUES ({_sql_lit('wf-g3-' + tag.lower())}, 'Phase E-1 G3 test')
            RETURNING id
            """,
            env,
        )
    )
    ver_id = int(
        _psql(
            f"""
            INSERT INTO wf.workflow_version (workflow_def_id, version_major, version_minor, is_active)
            VALUES ({def_id}, 1, 0, true)
            RETURNING id
            """,
            env,
        )
    )
    node_id = int(
        _psql(
            f"""
            INSERT INTO wf.workflow_node (workflow_version_id, node_type, node_key)
            VALUES ({ver_id}, 'ACTION', 'archive_sample')
            RETURNING id
            """,
            env,
        )
    )
    inst_id = int(
        _psql(
            f"""
            INSERT INTO wf.workflow_instance (workflow_version_id, status, context_json)
            VALUES (
              {ver_id},
              'RUNNING',
              {_sql_lit(json.dumps({"storageEndpointName": ep_name}))}::jsonb
            )
            RETURNING id
            """,
            env,
        )
    )
    node_exec_id = int(
        _psql(
            f"""
            INSERT INTO wf.node_execution (
              workflow_instance_id, workflow_node_id, status, input_json
            )
            VALUES (
              {inst_id},
              {node_id},
              'RUNNING',
              {_sql_lit(json.dumps({"storageEndpointName": ep_name, "objectKey": obj_key}))}::jsonb
            )
            RETURNING id
            """,
            env,
        )
    )
    _psql(
        f"""
        INSERT INTO wf.task_lease (
          node_execution_id, worker_id, lease_expires_at_utc, heartbeat_at_utc
        )
        VALUES ({node_exec_id}, {worker_id}, now() + interval '5 minutes', now())
        """,
        env,
    )

    # 1. Issue a storage_object DEK bound to patient code (never an identifier).
    dk_id = str(uuid.uuid4())
    issue_row = _psql(
        f"""
        SELECT data_key_id, subject_ref, object_key
        FROM wf.sp_worker_storage_data_key_issue(
          {worker_id}, {_sql_lit(worker_sess_tok)}, {_sql_lit(id_tok)}, {_sql_lit(client_ip)},
          {_sql_lit(dk_id)}, {_sql_lit(ep_name)}, {_sql_lit(obj_key)}, {_sql_lit(subject_code)},
          'openbao', 'transit/keys/goliath-kek', 'v1', 'd3JhcHBlZC1rZXktbWF0ZXJpYWw=',
          {node_exec_id}, 'corr-g3-issue-1'
        )
        """,
        env,
    )
    assert issue_row == f"{dk_id}|{subject_code}|{obj_key}"

    purpose_and_sub = _psql(
        f"SELECT purpose || '|' || subject_ref FROM portal.data_key WHERE data_key_id = {_sql_lit(dk_id)}",
        env,
    )
    assert purpose_and_sub == f"storage_object|{subject_code}"

    # 2. Release under active lease succeeds.
    rel_row = _psql(
        f"""
        SELECT data_key_id, wrapped_key_b64
        FROM wf.sp_worker_storage_data_key_release(
          {worker_id}, {_sql_lit(worker_sess_tok)}, {_sql_lit(id_tok)}, {_sql_lit(client_ip)},
          {_sql_lit(dk_id)}, {_sql_lit(ep_name)}, {_sql_lit(obj_key)},
          {node_exec_id}, 'corr-g3-rel-1'
        )
        """,
        env,
    )
    assert rel_row == f"{dk_id}|d3JhcHBlZC1rZXktbWF0ZXJpYWw="

    # 3. Release for a different object_key is refused.
    with pytest.raises(RuntimeError, match="not bound to endpoint"):
        _psql(
            f"""
            SELECT * FROM wf.sp_worker_storage_data_key_release(
              {worker_id}, {_sql_lit(worker_sess_tok)}, {_sql_lit(id_tok)}, {_sql_lit(client_ip)},
              {_sql_lit(dk_id)}, {_sql_lit(ep_name)}, {_sql_lit(other_obj_key)},
              {node_exec_id}, 'corr-g3-rel-badkey'
            )
            """,
            env,
        )

    # 4. Release outside an active task lease (expired lease) is refused.
    _psql(
        f"""
        UPDATE wf.task_lease
        SET lease_expires_at_utc = now() - interval '1 minute'
        WHERE node_execution_id = {node_exec_id}
        """,
        env,
    )
    with pytest.raises(RuntimeError, match="no active lease"):
        _psql(
            f"""
            SELECT * FROM wf.sp_worker_storage_data_key_release(
              {worker_id}, {_sql_lit(worker_sess_tok)}, {_sql_lit(id_tok)}, {_sql_lit(client_ip)},
              {_sql_lit(dk_id)}, {_sql_lit(ep_name)}, {_sql_lit(obj_key)},
              {node_exec_id}, 'corr-g3-rel-expired'
            )
            """,
            env,
        )

    # 5. Renew lease, then shred subject -> destroyed key CANNOT be released.
    _psql(
        f"""
        UPDATE wf.task_lease
        SET lease_expires_at_utc = now() + interval '5 minutes'
        WHERE node_execution_id = {node_exec_id}
        """,
        env,
    )
    _psql(
        f"""
        SELECT * FROM portal.sp_session_shred_subject(
          {_sql_lit(admin_tok)}, {_sql_lit(subject_code)}, NULL, 'E1 crypto-shred test'
        )
        """,
        env,
    )
    with pytest.raises(RuntimeError, match="DESTROYED|destroyed|shredded|not ACTIVE"):
        _psql(
            f"""
            SELECT * FROM wf.sp_worker_storage_data_key_release(
              {worker_id}, {_sql_lit(worker_sess_tok)}, {_sql_lit(id_tok)}, {_sql_lit(client_ip)},
              {_sql_lit(dk_id)}, {_sql_lit(ep_name)}, {_sql_lit(obj_key)},
              {node_exec_id}, 'corr-g3-rel-shredded'
            )
            """,
            env,
        )
