# GoliathOmics Identity Vault PostgreSQL schema (HIPAA Phase G — O18, Option 3 only)

Canonical ordered DDL for the **separate** GoliathOmics Identity Vault database used **only** when a partner selects **Option 3** (Goliath-held identity vault + de-identified external storage).

## Strict deployment boundary

- **Separate PostgreSQL database:** Deploy this schema onto a **dedicated PostgreSQL database** hosted on **BAA-covered infrastructure** (for example Neon Scale with a signed BAA or PostgreSQL on a BAA-covered host) that runs **GoliathApp's platform schema + `database/vault_schema/` ONLY**.
- **NEVER apply to the results-tier database:** `database/vault_schema/` is intentionally excluded from `scripts/domain_schema_order.sh` and `workflow_engine/sql_pg/apply_schema.sh`. Both `scripts/apply_identity_vault_schema.sh` and `01_omics_identity_vault.sql` fail closed if the target database contains `omics_clinical` or targets the live/legacy results databases (`GoliathOmics`, `GoliathOmics_v2`).
- **Separate encryption keys / OpenBao Transit mount:** Use a dedicated OpenBao Transit mount/KEK (G8) for the Identity Vault database, separate from the results-tier KEK, and keep all vault backups and Neon branches strictly on BAA-covered infrastructure.

## Apply order

1. Apply GoliathApp platform schema (`workflow_engine/sql_pg/apply_schema.sh` or `scripts/apply_goliathapp_schema.sh`) to the dedicated vault database.
2. Apply the Identity Vault schema:

```bash
export PGHOST=... PGPORT=5432 PGDATABASE=goliath_omics_vault PGUSER=... PGPASSWORD=...
export PGSSLMODE=verify-full
./scripts/apply_identity_vault_schema.sh
```

## Meta classes and security controls (`01_omics_identity_vault.sql`)

| Meta class | AuditReads | Restricted fields (G1 AES-256-GCM ciphertext only) | SQL class methods (`ImplKind = 'sql'`) |
| --- | --- | --- | --- |
| `omics/VaultSubject` | `true` | `full_name`, `date_of_birth`, `mrn`, `email`, `phone`, `external_identifier` | `Create`, `Upsert`, `Shred` (`RequiresStepUp = true`; calls `portal.sp_session_shred_subject`) |
| `omics/StudySubject` | `true` | — (opaque O22 random `subject_code` only) | `Assign` (CSPRNG O22-compliant code, unique per study) |
| `omics/ReidentificationLink` | `true` | — (links `(study_code, subject_code)` to `omics/VaultSubject`) | `Reidentify` (`RequiresStepUp = true`, PHI-free justification, optional `break_glass_grant_id`, fails closed if shredded, appends to `omics_vault.reidentification_audit_ledger`) |
| `omics/FileNameLink` | `true` | `original_filename` | `Register`, `Resolve` (`RequiresStepUp = true`, audited in `omics_vault.reidentification_audit_ledger`) |

All timestamps are UTC `timestamptz` (`*_at_utc`). `omics_vault.reidentification_audit_ledger` is registered with `portal.sp_ledger_register` and verified by `portal.fn_ledger_verify_all() = 0`.
