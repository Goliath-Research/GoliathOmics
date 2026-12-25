#!/usr/bin/env bash
# Apply GoliathOmics PostgreSQL domain schema (legacy entry; delegates to child-app apply).
# Run after GoliathApp workflow_engine/sql_pg/apply_schema.sh on the same database.
#
# Canonical DDL lives in database/schema/ (scripts/apply_domain_schema.sh).
# SCRIPTS= below is kept for scripts/bundle_omics_sql.py (legacy sql_pg filenames).
#
# Example:
#   export PGHOST=localhost PGPORT=5432 PGDATABASE=goliath PGUSER=postgres PGPASSWORD='...'
#   bash /path/to/GoliathApp/workflow_engine/sql_pg/apply_schema.sh
#   bash ./apply_schema.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

# shellcheck source=../../scripts/domain_schema_order.sh
source "$REPO_ROOT/scripts/domain_schema_order.sh"

# Listed explicitly so scripts/bundle_omics_sql.py can parse apply order (must match
# DOMAIN_SCHEMA_LEGACY_NAMES in domain_schema_order.sh).
# shellcheck disable=SC2034
SCRIPTS=(
  portal_clinical_schema.sql
  portal_sample_extras_schema.sql
  legacy_cross_schema_fks.sql
  portal_clinical_api.sql
  portal_clinical_api_parity.sql
  portal_clinical_nav.sql
  cfg_analyte_catalog.sql
  omics_semantic_mvp.sql
  portal_semantic_row_types.sql
  omics_meta_clinical_classes.sql
  omics_meta_semantic_writes.sql
  omics_meta_backfill_api.sql
  omics_lab_inv_bridge.sql
  omics_inv_semantic.sql
  omics_meta_domain_classes.sql
  omics_portal_host_nav.sql
  omics_meta_clinical_class_reconcile.sql
  omics_study_meta_link.sql
  omics_meta_legacy_class_fold.sql
  omics_clinical_record_history.sql
  omics_utc_timestamps.sql
  omics_run_alignment_objects.sql
  omics_field_sensitivity_and_audit.sql
  omics_identifier_code_policy.sql
  omics_consent_and_dua.sql
  omics_results_intake.sql
  omics_file_kinds_and_deid.sql
  omics_egress_policy.sql
  omics_history_cleanup.sql
  omics_remote_admin_session.sql
  omics_storage_inventory_and_integrity.sql
  omics_storage_monitoring_and_retention.sql
  omics_erasure_and_restricted_fields.sql
  omics_semantic_ui_phase4.sql
  omics_semantic_meta_key.sql
  omics_restricted_source_columns.sql
  omics_sample_code_and_restricted_fields.sql
  omics_storage_endpoint_hardening.sql
  omics_stored_object_reencryption.sql
  omics_nav_rbac_and_delete_locks.sql
  omics_row_level_security.sql
)

exec bash "$REPO_ROOT/scripts/apply_domain_schema.sh"
