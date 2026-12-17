# GoliathOmics Exograph project (merged GoliathApp + GoliathOmics catalog)

Catalog-driven GraphQL and MCP façade generated from the merged **GoliathApp** (`core.*`, `inv.*`) and **GoliathOmics** (`omics.*`) semantic catalogs.

`src/index.exo` and `src/semantic.ts` are **generated** by `goliath-exograph-gen`. Do not edit them by hand.

## Regenerating and drift check

```bash
# 1. Regenerate GoliathOmics semantic catalog and composite row types
goliath-omics-semantic-export \
  --catalog schemas/semantic/catalog.json \
  -o database/schema/09_portal_semantic_row_types.sql

# 2. Regenerate merged Exograph schema + Deno runtime from pinned GoliathApp + GoliathOmics catalogs
goliath-exograph-gen \
  --catalog /path/to/GoliathApp/schemas/semantic/catalog.json \
  --catalog schemas/semantic/catalog.json \
  --out exo

# 3. Verify zero drift (enforced in CI)
goliath-exograph-gen \
  --catalog /path/to/GoliathApp/schemas/semantic/catalog.json \
  --catalog schemas/semantic/catalog.json \
  --out exo --check
```

## Security & HIPAA G1 parity

- Connect as least-privilege `goliath_portal` through `EXO_POSTGRES_URL` with `sslmode=verify-full` in production. Do **not** set `EXO_POSTGRES_READ_WRITE`.
- Every query and mutation requires a non-empty JWT `session_token` via `@access(PortalAuthContext.session_token != "")` and forwards it to `portal.sp_*` PostgreSQL procedures (preserving RLS, active-role checks, tenant scoping, and audit logging).
- HIPAA G1 `'restricted'` attributes (`omics/Patient.external_id`, `omics/Patient.year_born`) are emitted with `@access(false)` on Exograph DTO fields, stripped from all runtime query responses in `src/semantic.ts`, and rejected from plaintext mutations so ciphertext never leaks and step-up/vault encryption boundaries remain intact.
