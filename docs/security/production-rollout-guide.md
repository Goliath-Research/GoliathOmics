# Production Rollout Guide (HIPAA-Aligned Safeguards)

!!! warning "Built with HIPAA-aligned safeguards — not a compliance claim"
    **GoliathOmics and GoliathApp are built with HIPAA-aligned technical safeguards** (field-level AES-256-GCM envelope encryption, client-side `GLTHENC1` file encryption with lease-bound keys, read auditing on sensitive Meta classes, fail-closed production key-provider checks, and hash-chained tamper-evident ledgers).

    **Software alone does not constitute HIPAA compliance or certification.** Before admitting real protected health information (PHI) or identifiable clinical data, your organization must still complete and maintain all non-software administrative, physical, and legal HIPAA requirements:

    1. **Written Risk Analysis & Risk Management Plan (45 CFR § 164.308(a)(1)):** Complete the [risk analysis & management draft](program/risk-analysis-and-management.md), resolve open decisions (`OD1`–`OD16`), and obtain owner sign-off.
    2. **Policies, Procedures & Officer Designations (45 CFR § 164.316):** Finalize [HIPAA policies & procedures](program/hipaa-policies-and-procedures.md), formally designate Privacy and Security Officers, and establish 6-year documentation retention.
    3. **Workforce Training & Access Governance (45 CFR § 164.308(a)(5)):** Complete [workforce security training & attestations](program/workforce-training-and-attestation.md) before issuing production credentials.
    4. **Business Associate Agreements (BAAs) & Partner DUAs (45 CFR § 164.308(b), § 164.502(e)):** Execute vendor/subcontractor BAAs (e.g., PostgreSQL/Neon, cloud hosting, Identity Vault BAA if Option 3 is used), signed partner DUAs and coded-ID attestations (`O23`), and a statistician Expert Determination (`OD3` / `O14`) where applicable — tracked in the [BAA & DUA tracker](program/baa-and-dua-tracker.md).

Use this ordered checklist to roll out the security hardening changes into production. **Do not combine gates or run ahead:** every gate requires explicit owner approval (`OK`) before moving to the next gate.

---

## Gate 0 — Pre-flight verification & fail-closed key provider check

1. Confirm all CI security checks (`security.yml`) and the synthetic full-flow test pass on the pinned commits of **GoliathApp** and **GoliathOmics**:
   ```bash
   python -m pytest tests/test_hipaa_full_flow_and_leak_review.py -q
   ```
2. Verify that production environments export `GOLIATH_ENV=production` (or `GOLIATH_REAL_DATA_TARGET=1`), `GOLIATH_KEY_PROVIDER=openbao`, and OpenBao TLS/AppRole configuration (`PGSSLMODE=verify-full`, `PGSSLROOTCERT=/etc/ssl/certs/ca-certificates.crt`).
3. Confirm no `LocalKeyProvider`, `LocalSecretProvider`, or `LocalDevStorageKeySession` settings exist in production env files.

> **STOP — Wait for Owner OK:** Confirm pre-flight checks and OpenBao Transit readiness before creating branches or touching any database.

---

## Gate 1 — Create Neon backup branch & rehearse on disposable branch

> **Never modify the legacy read-only `GoliathOmics` database.** Target only the designated results-tier / deployment database (e.g., `GoliathOmics_v2`).

1. Take an immediate pre-rollout Neon backup branch (or PostgreSQL snapshot):
   ```bash
   neon branches create --project-id <project-id> --parent main --name backup-pre-hipaa-rollout-$(date -u +%Y%m%dT%H%M%SZ)
   ```
2. Create a separate **disposable rehearsal branch**, apply Gates 2–8 on synthetic/non-production data, and confirm clean verification.
3. Delete or reset only the disposable rehearsal branch after verifying results (keep the pre-rollout backup branch until rollout sign-off is complete).

> **STOP — Wait for Owner OK:** Confirm the backup branch exists and the disposable-branch rehearsal succeeded before applying schemas to production.

---

## Gate 2 — Apply OpenBao policies, GoliathApp SQL, and GoliathOmics schemas (`01_*`–`39_*`)

1. Apply the updated OpenBao policy (`deploy/openbao/policies/goliath-gateway.hcl` in GoliathApp) on the OpenBao server. If using Option 3 (Identity Vault), provision a dedicated Transit KEK/mount for the vault DB.
2. Verify PostgreSQL connection uses `PGSSLMODE=verify-full` and apply pinned GoliathApp SQL followed by GoliathOmics schemas (`database/schema/01_*` through `39_*` via `scripts/domain_schema_order.sh`) and Meta/semantic seeds (`goliath-omics-seed-meta-classes`, `goliath-omics-seed-semantic`).
3. Verify schema & ledger health before running data migrations:
   ```sql
   SELECT portal.sp_security_meta_verify_production();
   SELECT count(*) FROM portal.fn_ledger_verify_all();  -- must return 0
   ```

> **STOP — Wait for Owner OK:** Confirm `fn_ledger_verify_all()` returns `0` and zero production check errors before migrating Patient records.

---

## Gate 3 — Patient restricted-field encryption (PR-A)

1. Run the read-only dry-run audit first:
   ```bash
   python3 scripts/migrate_patient_restricted_fields.py --require-key-provider
   ```
   Review `patients_with_plaintext_before` and `live_meta_unencrypted_before` in the JSON report.
2. After approval, apply idempotent G1 encryption (moves restricted `ExternalID` / `YearBorn` to `$goliath_enc=v1` Meta envelopes and sets SQL columns to `NULL`):
   ```bash
   python3 scripts/migrate_patient_restricted_fields.py --apply --require-key-provider
   ```
3. Confirm `patients_with_plaintext_after == 0`, `live_meta_unencrypted_after == 0`, and `ledger_verify_failures == 0`.

> **STOP — Wait for Owner OK:** Review the Patient migration JSON report before scrubbing historical tables.

---

## Gate 4 — Patient restricted-field history scrub (PR-B)

1. Inspect legacy plaintext counts in `"Meta"."ObjValuesHistory"` and `omics_clinical.record_history` (dry-run default):
   ```bash
   python3 scripts/scrub_patient_restricted_history.py
   ```
2. After approval, scrub in place per table and re-chain H1 ledger hashes (fails closed if any live Patient plaintext remains):
   ```bash
   python3 scripts/scrub_patient_restricted_history.py --apply
   ```
3. Verify `rows_with_plaintext_after == 0`, `ledger_verify_failures_all == 0`, and `audit_id` recorded in `portal.security_admin_audit`.

> **STOP — Wait for Owner OK:** Confirm clean history scrub and `portal.fn_ledger_verify_all() = 0` before migrating Sample records.

---

## Gate 5 — SampleCode backfill & Sample restricted-field encryption (PR-C)

1. Inspect `Samples` plaintext rows and duplicate `sample_name` fields on runs/alignments (dry-run):
   ```bash
   python3 scripts/migrate_sample_restricted_fields.py --require-key-provider
   python3 scripts/drop_deprecated_sample_name_duplicates.py
   ```
2. After approval, encrypt `Samples` restricted fields (`SampleName`, `Age`, `Height`, `Weight`, `Extras`) via G1 and backfill `SampleCode` / clear duplicate `sample_name`:
   ```bash
   python3 scripts/migrate_sample_restricted_fields.py --apply --require-key-provider
   ```
3. Keep `scripts/drop_deprecated_sample_name_duplicates.py` in dry-run until a separate release/change ticket is approved (`--apply --owner-approved --confirm-drop-deprecated-sample-name`).

> **STOP — Wait for Owner OK:** Confirm `samples_with_plaintext_after == 0`, `live_meta_unencrypted_after == 0`, and `ledger_verify_failures == 0` before hardening external storage.

---

## Gate 6 — QNAP / S3 storage hardening & read-only endpoint verification (PR-E)

1. Apply the manual QNAP / S3 console settings in [QNAP S3-compatible endpoint hardening](../deploy-targets.md#qnap-s3-compatible-endpoint-hardening--manual-operator-checklist-pr-e): TLS-only bucket policy denying HTTP, bucket versioning, Object Lock / retention, and least-privilege per-environment access keys injected by env-var/secret-file name only (`QNAP_S3_*`).
2. Record endpoint hardening in `omics/StorageLocation` via `omics_clinical.sp_storage_location_configure_hardening(...)`.
3. Run the strictly read-only endpoint verifier first:
   ```bash
   python3 scripts/verify_storage_endpoint.py \
     --endpoint-url https://<qnap-host>:<port> \
     --bucket <bucket-name> \
     --location-code <location-code>
   ```
4. With approval, optionally run a synthetic encrypted write-probe under `_goliath_verify_probe` (automatically deleted in `finally`):
   ```bash
   python3 scripts/verify_storage_endpoint.py ... --write-probe
   ```

> **STOP — Wait for Owner OK:** Confirm TLS (`verify-full`), Object Lock/versioning status, credential presence, and ciphertext write-probe success before re-encrypting legacy objects.

---

## Gate 7 — Legacy plaintext FASTQ re-encryption (PR-F `--apply`)

Follow [Re-encrypt legacy plaintext FASTQ objects](../operators/reencrypt-legacy-storage-objects.md):

1. Run dry-run inventory (prints counts and byte sizes only — no patient codes, object keys, or secrets):
   ```bash
   python3 scripts/reencrypt_legacy_storage_objects.py --endpoint <location-code> --study <STUDY_CODE>
   ```
2. After approval, re-encrypt in resumable batches per endpoint and study using production `LeaseBoundStorageKeySession` (never pass `--allow-local-dev-keys` in production):
   ```bash
   python3 scripts/reencrypt_legacy_storage_objects.py \
     --apply \
     --endpoint <location-code> \
     --study <STUDY_CODE> \
     --batch-size 25
   ```
   Repeat until `reencrypted_count == 0`.
3. Re-run dry-run inventory to confirm `legacy_plaintext_count == 0`, and check `SELECT count(*) FROM portal.fn_ledger_verify_all();` returns `0`.

> **STOP — Wait for Owner OK:** Confirm every replacement `omics/StoredObject` is `VERIFIED`, legacy rows are `SUPERSEDED`, and `fn_ledger_verify_all() = 0` before deleting any legacy plaintext copy.

---

## Gate 8 — Separate, owner-approved deletion of superseded plaintext (PR-F)

Only after Gate 7 verification passes and explicit owner sign-off is logged:

```bash
python3 scripts/reencrypt_legacy_storage_objects.py \
  --delete-plaintext \
  --owner-approved \
  --endpoint <location-code> \
  --study <STUDY_CODE> \
  --batch-size 25
```

Confirm Object-Locked rows (`locked_until_utc > now() AT TIME ZONE 'UTC'`) remain skipped (`skipped_locked_count`) until lock expiration, unlocked superseded originals are deleted and marked `DELETED` in `omics_clinical.stored_object_event`, and `portal.fn_ledger_verify_all()` returns `0`.

> **STOP — Wait for Owner OK:** Confirm deletion counts and ledger integrity before final cutover checks.

---

## Gate 9 — Restore drill, repo/cron hygiene, & organizational sign-off

1. Execute an O20 restore drill against a fresh disposable Neon branch (`scripts/omics_restore_drill_verify.py`) and record `platform/RestoreDrill`.
2. Verify **GitHub Secret Scanning** and **Push Protection** are enabled on both `Goliath-Research/GoliathApp` and `Goliath-Research/GoliathOmics`.
3. Confirm scheduled jobs are active for `sp_dua_expire_due()`, `sp_institution_code_attestation_expire_due()`, `omics/DeidentificationDetermination.ExpireDue`, `omics/RemoteAdminSession.ExpireDue`, OpenBao snapshots, and quarterly restore drills.
4. Confirm all organizational and legal prerequisites from the top of this guide (Risk Analysis, Policies/Officers, Workforce Training, signed BAAs/DUAs, and Expert Determination) are approved and archived.

> **STOP — Final Owner OK:** Only after written owner approval of Gate 9 should production workloads with sensitive clinical/identifiable data be enabled.
