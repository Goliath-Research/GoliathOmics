# Re-encrypt legacy plaintext FASTQ objects (PR-F)

This operator runbook describes how to migrate legacy plaintext FASTQ objects recorded in `omics/StoredObject` to client-side `GLTHENC1` AES-256-GCM ciphertext using `scripts/reencrypt_legacy_storage_objects.py` as part of our HIPAA-aligned safeguards.

All timestamps recorded by the script and SQL methods are UTC (`timestamptz`). The script never prints patient identifiers (`subject_code`), object keys, encryption keys, or credential values.

## Prerequisites

- PostgreSQL connection configured with verified TLS (`PGSSLMODE=verify-full` and `PGSSLROOTCERT`).
- `database/schema/39_omics_stored_object_reencryption.sql` applied on the target database (extends existing `omics/StoredObject` and `omics_clinical.stored_object` / `stored_object_event`; no new `platform/*` classes).
- Active production key provider (`LeaseBoundStorageKeySession` backed by GoliathApp G3 / OpenBao Transit). In production mode (`GOLIATH_ENV=production` or `GOLIATH_REAL_DATA_TARGET=1`), the script fails closed if no production key provider is available.
- Per-environment storage endpoint credentials provided by env-var / secret-file name only (`QNAP_S3_ACCESS_KEY_ID`, `QNAP_S3_SECRET_ACCESS_KEY`, or `QNAP_S3_CREDENTIALS_FILE`, plus `QNAP_S3_CA_BUNDLE` for custom CAs).

## Step 1 — Create a Neon backup branch first

Before running any write step against a real database, create a point-in-time Neon backup branch (or PostgreSQL snapshot) so you have an immediate rollback point:

```bash
# Example using Neon CLI (adjust project/branch names for your environment)
neon branches create --project-id <project-id> --parent main --name backup-pre-reencrypt-$(date -u +%Y%m%dT%H%M%SZ)
```

Never point the script at live production Neon or a real QNAP bucket without first taking a backup branch and completing Step 2.

## Step 2 — Rehearse on a disposable branch

1. Create a disposable Neon branch and a non-production staging bucket with synthetic (`TST-*`) FASTQ objects.
2. Run Steps 3–6 below against that disposable branch and staging bucket.
3. Confirm `SELECT count(*) FROM portal.fn_ledger_verify_all();` returns `0`, that the new encrypted objects start with `GLTHENC1` and decrypt cleanly, and that Object-Locked rows are skipped during gated deletion.

## Step 3 — Dry-run inventory (default)

Running `scripts/reencrypt_legacy_storage_objects.py` with no write flags performs a strictly read-only inventory grouped by storage endpoint and study prefix, reporting counts and byte sizes only:

```bash
python3 scripts/reencrypt_legacy_storage_objects.py
# Or filter to a specific endpoint and study:
python3 scripts/reencrypt_legacy_storage_objects.py \
  --endpoint goliath-qnap-longterm \
  --study STU01
```

Review `totals.legacy_plaintext_count`, `totals.legacy_plaintext_bytes`, and `groups[]` before applying changes.

## Step 4 — Apply per endpoint and study (resumable & idempotent)

`--apply` requires both `--endpoint` and `--study` and bounds work per run with `--batch-size` (default `25`). For each legacy plaintext FASTQ in the batch, the script:

1. Streams the legacy object into a `0700` local temporary directory (off `/work`) and verifies its SHA-256 against `omics_clinical.stored_object.plaintext_sha256`.
2. Encrypts the stream to `GLTHENC1` via `LeaseBoundStorageKeySession` and uploads the ciphertext under a new UUID v4 object key (`<study_code>/<uuid4>.<ext>`).
3. Reads the uploaded ciphertext back from S3, verifies the `GLTHENC1` header, decrypts it, and verifies the plaintext SHA-256 round trip.
4. Registers (`sp_stored_object_register`), verifies (`sp_stored_object_verify`), and links (`sp_stored_object_mark_superseded`) the replacement `omics/StoredObject` record with `data_key_id`, `plaintext_sha256`, `ciphertext_sha256`, `key_provider_ref`, and UTC `superseded_at_utc` in Meta and the append-only `omics_clinical.stored_object_event` ledger.

```bash
python3 scripts/reencrypt_legacy_storage_objects.py \
  --apply \
  --endpoint goliath-qnap-longterm \
  --study STU01 \
  --batch-size 25
```

Repeat the command until `reencrypted_count` is `0`. Reruns are safe and idempotent: objects already `SUPERSEDED`, `DELETED`, or encrypted are skipped automatically.

## Step 5 — Verify Meta & ledger integrity

After `--apply` completes for a study:

1. Re-run the dry-run inventory (Step 3) and confirm `legacy_plaintext_count = 0` and `superseded_count` matches the migrated objects.
2. Verify append-only ledger integrity in PostgreSQL:

```sql
SELECT count(*) FROM portal.fn_ledger_verify_all();  -- must return 0
```

## Step 6 — Separate, owner-approved plaintext deletion (off by default)

Plaintext originals are **never** deleted during `--apply`. Only after Step 5 verification passes and explicit owner approval is recorded, run the separate gated deletion step:

```bash
python3 scripts/reencrypt_legacy_storage_objects.py \
  --delete-plaintext \
  --owner-approved \
  --endpoint goliath-qnap-longterm \
  --study STU01 \
  --batch-size 25
```

Deletion behavior:

- Refuses to run without `--owner-approved`, `--endpoint`, and `--study`.
- Deletes only legacy rows with `status = 'SUPERSEDED'` whose replacement object has `status = 'VERIFIED'`, `data_key_id IS NOT NULL`, and `ciphertext_sha256 IS NOT NULL`.
- Respects Object Lock / `locked_until_utc`: any row with `locked_until_utc > now() AT TIME ZONE 'UTC'` is skipped (`skipped_locked_count`) and left untouched until retention expires.
- Records each deletion through `omics_clinical.sp_stored_object_delete` (`reason_code = 'legacy_plaintext_reencrypted_delete'`) in Meta and the append-only `stored_object_event` ledger.
