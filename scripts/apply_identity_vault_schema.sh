#!/usr/bin/env bash
# Apply GoliathOmics Identity Vault PostgreSQL DDL (HIPAA Phase G — O18, Option 3 only).
#
# DEPLOYMENT BOUNDARY:
#   Run ONLY on a dedicated, separate PostgreSQL Identity Vault database hosted on
#   BAA-covered infrastructure after GoliathApp platform schema is applied.
#   NEVER run on the results-tier database (GoliathOmics_v2) or the legacy read-only
#   GoliathOmics database.
#
# Example:
#   export PGHOST=localhost PGPORT=5432 PGDATABASE=goliath_omics_vault PGUSER=postgres
#   export PGPASSWORD='...'
#   ./scripts/apply_identity_vault_schema.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
VAULT_SCHEMA_DIR="$REPO_ROOT/database/vault_schema"

VAULT_SCHEMA_SCRIPTS=(
  01_omics_identity_vault.sql
)

: "${PGHOST:?Set PGHOST (libpq host)}"
export PGPORT="${PGPORT:-5432}"
: "${PGDATABASE:?Set PGDATABASE (libpq database name)}"
: "${PGUSER:?Set PGUSER (libpq user)}"
export PGSSLMODE="${PGSSLMODE:-verify-full}"
case "$PGSSLMODE" in
  verify-full|verify-ca) ;;
  *)
    echo "Refusing weak or unsupported PGSSLMODE=${PGSSLMODE}; must be verify-full or verify-ca." >&2
    exit 1
    ;;
esac
if [[ -z "${PGSSLROOTCERT:-}" && -f /etc/ssl/certs/ca-certificates.crt ]]; then
  export PGSSLROOTCERT="/etc/ssl/certs/ca-certificates.crt"
fi

if [[ -z "${PGPASSWORD:-}" && -z "${PGPASSFILE:-}" ]]; then
  echo "Set PGPASSWORD or PGPASSFILE for database authentication." >&2
  exit 1
fi

if ! command -v psql >/dev/null 2>&1; then
  echo "psql is not on PATH; install postgresql-client." >&2
  exit 1
fi

# Guardrail: refuse applying the Identity Vault schema onto results-tier or legacy DBs.
db_lower="$(printf '%s' "$PGDATABASE" | tr '[:upper:]' '[:lower:]')"
case "$db_lower" in
  goliathomics|goliath_omics|goliathomics_v2|goliath_omics_v2|goliath_omics_ci|postgres|template0|template1)
    echo "Refusing to apply Identity Vault schema to protected/results-tier database: ${PGDATABASE}" >&2
    exit 1
    ;;
esac

for name in "${VAULT_SCHEMA_SCRIPTS[@]}"; do
  path="$VAULT_SCHEMA_DIR/$name"
  if [[ ! -f "$path" ]]; then
    echo "missing identity vault schema file: $path" >&2
    exit 1
  fi
done

echo "[INFO] GoliathOmics Identity Vault schema: database=${PGDATABASE} host=${PGHOST}"
psql -X -q -v ON_ERROR_STOP=1 -c "SELECT current_user AS db_user, version();"

has_omics_clinical="$(psql -X -q -v ON_ERROR_STOP=1 -t -A -c \
  "SELECT EXISTS (SELECT 1 FROM information_schema.schemata WHERE schema_name = 'omics_clinical');")"
if [[ "$has_omics_clinical" == "t" ]]; then
  echo "Refusing to apply Identity Vault schema: target database ${PGDATABASE} already contains omics_clinical (results tier)." >&2
  exit 1
fi

has_meta="$(psql -X -q -v ON_ERROR_STOP=1 -t -A -c \
  "SELECT EXISTS (SELECT 1 FROM information_schema.schemata WHERE schema_name = 'Meta');")"
if [[ "$has_meta" != "t" ]]; then
  echo "Target database ${PGDATABASE} is missing GoliathApp platform schema (\"Meta\"); apply GoliathApp schema first." >&2
  exit 1
fi

for name in "${VAULT_SCHEMA_SCRIPTS[@]}"; do
  echo "[INFO] applying database/vault_schema/${name}"
  psql -X -q -v ON_ERROR_STOP=1 -f "$VAULT_SCHEMA_DIR/$name"
done

echo "[INFO] identity vault schema apply complete (${#VAULT_SCHEMA_SCRIPTS[@]} files)"
