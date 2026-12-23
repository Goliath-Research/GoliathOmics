#!/usr/bin/env bash
# Canonical GoliathOmics domain DDL apply order.
# Source this file from apply_domain_schema.sh and workflow_engine/sql_pg/apply_schema.sh.
#
# Canonical files live under database/schema/. workflow_engine/sql_pg/ keeps legacy
# filenames as symlinks for one release cycle (bundle_omics_sql.py, omics-sql/).

DOMAIN_SCHEMA_SCRIPTS=(
  01_portal_clinical_schema.sql
  02_portal_sample_extras_schema.sql
  03_legacy_cross_schema_fks.sql
  04_portal_clinical_api.sql
  05_portal_clinical_api_parity.sql
  06_portal_clinical_nav.sql
  07_cfg_analyte_catalog.sql
  08_omics_semantic_mvp.sql
  09_portal_semantic_row_types.sql
  10_omics_meta_clinical_classes.sql
  11_omics_meta_semantic_writes.sql
  12_omics_meta_backfill_api.sql
  13_omics_lab_inv_bridge.sql
  14_omics_inv_semantic.sql
  15_omics_meta_domain_classes.sql
  16_omics_portal_host_nav.sql
  17_omics_meta_clinical_class_reconcile.sql
  18_omics_study_meta_link.sql
  19_omics_meta_legacy_class_fold.sql
  20_omics_clinical_record_history.sql
  21_omics_utc_timestamps.sql
  22_omics_run_alignment_objects.sql
  23_omics_field_sensitivity_and_audit.sql
  24_omics_identifier_code_policy.sql
  25_omics_consent_and_dua.sql
  26_omics_results_intake.sql
  27_omics_file_kinds_and_deid.sql
  28_omics_egress_policy.sql
  29_omics_history_cleanup.sql
  30_omics_remote_admin_session.sql
  31_omics_storage_inventory_and_integrity.sql
  32_omics_storage_monitoring_and_retention.sql
  33_omics_erasure_and_restricted_fields.sql
  34_omics_semantic_ui_phase4.sql
  35_omics_semantic_meta_key.sql
  36_omics_restricted_source_columns.sql
  37_omics_sample_code_and_restricted_fields.sql
  38_omics_storage_endpoint_hardening.sql
  39_omics_stored_object_reencryption.sql
  40_omics_nav_rbac_and_delete_locks.sql
  41_omics_row_level_security.sql
)

# Legacy sql_pg names (same order); used by release bundles and apply_schema.sh SCRIPTS=.
DOMAIN_SCHEMA_LEGACY_NAMES=(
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

if ((${#DOMAIN_SCHEMA_SCRIPTS[@]} != ${#DOMAIN_SCHEMA_LEGACY_NAMES[@]})); then
  echo "domain_schema_order.sh: canonical and legacy name lists differ in length" >&2
  exit 1
fi
