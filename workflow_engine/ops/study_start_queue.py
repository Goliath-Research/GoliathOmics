"""Drain cfg.study_start_request rows: bake once, then portal.sp_create_and_start_instance.

Portal never finalizes. This ops path loads the published cfg.site document via
``portal.fn_published_site_document(site_id)`` (falling back to the work-root site
manifest when that function returns null or is not installed), loads profile /
procedure from materialized ``/work``, and calls ``finalize_instance_context`` once.
"""

from __future__ import annotations

import json
import logging
import os
import socket
from typing import Any, Dict, Optional

from ops._paths import ensure_import_paths

logger = logging.getLogger(__name__)


def _parse_json(value: Any) -> Any:
    if value is None:
        return {}
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    if isinstance(value, str):
        text = value.strip()
        return json.loads(text) if text else {}
    return value



def load_published_site_document(db: Any, site_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """Return the published cfg.site document, or None so callers can use the file manifest.

    Prefers ``portal.fn_published_site_document`` (GoliathApp). If that function is
    not installed, reads ``cfg.site`` directly with the same published/default rule
    study start already uses.
    """
    try:
        row = db._fetch_one(
            "SELECT portal.fn_published_site_document(%s) AS document",
            (site_id,),
        )
    except Exception:
        logger.debug("portal.fn_published_site_document unavailable; trying cfg.site", exc_info=True)
        row = None
        if site_id is not None:
            try:
                row = db._fetch_one(
                    "SELECT document_json AS document FROM cfg.site "
                    "WHERE id = %s AND status = 'published'",
                    (site_id,),
                )
            except Exception:
                logger.debug("cfg.site lookup by id failed", exc_info=True)
                return None
        else:
            try:
                row = db._fetch_one(
                    "SELECT document_json AS document FROM cfg.site "
                    "WHERE status = 'published' "
                    "ORDER BY CASE WHEN name = 'default' THEN 0 ELSE 1 END, id DESC "
                    "LIMIT 1",
                    (),
                )
            except Exception:
                logger.debug("cfg.site default lookup failed", exc_info=True)
                return None
    if not row:
        return None
    raw = row.get("document") if isinstance(row, dict) else None
    parsed = _parse_json(raw)
    return parsed if isinstance(parsed, dict) and parsed else None


def _claim(db: Any, claimed_by: str, lease_seconds: int) -> Optional[Dict[str, Any]]:
    row = db._fetch_one(
        "SELECT * FROM portal.sp_claim_study_start_request(%s, %s)",
        (claimed_by, lease_seconds),
    )
    return row


def _complete(db: Any, request_id: int, instance_id: int) -> None:
    db._exec_proc(
        "SELECT * FROM portal.sp_complete_study_start_request(%s, %s)",
        (request_id, instance_id),
    )


def _fail(db: Any, request_id: int, error_message: str) -> None:
    msg = (error_message or "failed")[:4000]
    db._exec_proc(
        "SELECT * FROM portal.sp_fail_study_start_request(%s, %s)",
        (request_id, msg),
    )


def _overlay(db: Any, study_row_id: int) -> Dict[str, Any]:
    row = db._fetch_one(
        "SELECT * FROM portal.sp_get_study_action_config_overlay(%s)",
        (study_row_id,),
    )
    if not row:
        return {}
    raw = row.get("action_config_overlay")
    parsed = _parse_json(raw)
    return parsed if isinstance(parsed, dict) else {}


def check_study_authorization(
    db: Any,
    study_row_id: int,
    *,
    subject_codes: Optional[list[str]] = None,
    required_use: Optional[str] = None,
) -> Dict[str, Any]:
    """Call ``omics_clinical.fn_study_check_authorization`` (HIPAA O12).

    Returns ``{"authorized": bool, "reason_code": str}``; fails closed on missing result.
    """
    row = db._fetch_one(
        "SELECT omics_clinical.fn_study_check_authorization(%s, %s::text[], %s) AS auth_result",
        (study_row_id, subject_codes, required_use),
    )
    if not row:
        return {"authorized": False, "reason_code": "authorization_check_unavailable"}
    parsed = _parse_json(row.get("auth_result"))
    if not isinstance(parsed, dict):
        return {"authorized": False, "reason_code": "authorization_check_invalid"}
    return parsed


def assert_study_authorized(
    db: Any,
    study_row_id: int,
    *,
    subject_codes: Optional[list[str]] = None,
    required_use: Optional[str] = None,
) -> None:
    """Refuse workflow start unless study has an active DUA and active consents (HIPAA O12)."""
    res = check_study_authorization(
        db, study_row_id, subject_codes=subject_codes, required_use=required_use
    )
    if not res.get("authorized"):
        reason = str(res.get("reason_code") or "unauthorized")
        raise PermissionError(f"study_authorization_refused:{reason}")


def _create_and_start(
    db: Any,
    *,
    workflow_version_id: int,
    context: Dict[str, Any],
    study_row_id: int,
    pipeline_profile_id: Optional[int],
    assay_procedure_id: Optional[int],
    site_id: Optional[int],
    storage_profile_id: Optional[int],
) -> int:
    row = db._fetch_one(
        "SELECT id, workflow_version_id, status "
        "FROM portal.sp_create_and_start_instance("
        "%s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s)",
        (
            workflow_version_id,
            json.dumps(context),
            None,
            study_row_id,
            None,
            pipeline_profile_id,
            site_id,
            storage_profile_id,
            assay_procedure_id,
        ),
    )
    if not row:
        raise RuntimeError("portal.sp_create_and_start_instance returned no row")
    instance_id = row.get("id") or row.get("workflow_instance_id")
    if instance_id is None:
        raise RuntimeError("portal.sp_create_and_start_instance returned no id")
    return int(instance_id)


def _build_body(row: Dict[str, Any], overlay: Dict[str, Any]) -> Dict[str, Any]:
    intent = _parse_json(row.get("request_json"))
    if not isinstance(intent, dict):
        intent = {}
    body = dict(intent)
    body["workflow_version_id"] = int(row["workflow_version_id"])
    body["cfgStudyRowId"] = int(row["study_row_id"])
    if overlay:
        body["actionConfig"] = overlay
    if not body.get("projectPath"):
        raise ValueError("request_json.projectPath is required (materialize study first)")
    return body


def process_one_request(db: Any, row: Dict[str, Any]) -> Dict[str, Any]:
    """Bake + create/start/link one claimed row. Caller owns claim/complete/fail."""
    ensure_import_paths()
    from ops.sample_lifecycle import plan_sample_prep_instance_context
    from ops.study_lifecycle import plan_study_validation_instance_context

    study_row_id = int(row["study_row_id"])
    overlay = _overlay(db, study_row_id)
    body = _build_body(row, overlay)
    site_doc = load_published_site_document(db, row.get("site_id"))
    if site_doc and not body.get("siteConfig"):
        body["siteConfig"] = site_doc
    stage = str(row["stage"])
    if stage == "sample_prep":
        context = plan_sample_prep_instance_context(db, body)
    elif stage == "study_validation":
        context = plan_study_validation_instance_context(body)
    else:
        raise ValueError(f"unsupported stage: {stage}")

    if (
        os.environ.get("GOLIATH_REQUIRE_STUDY_AUTH", "").strip() == "1"
        or os.environ.get("GOLIATH_REAL_DATA_TARGET", "").strip() == "1"
    ):
        raw_codes = body.get("subjectCodes") or context.get("subjectCodes")
        subject_codes = (
            [str(c) for c in raw_codes if c] if isinstance(raw_codes, list) else None
        )
        required_use = body.get("permittedUse")
        assert_study_authorized(
            db,
            study_row_id,
            subject_codes=subject_codes,
            required_use=str(required_use) if required_use else None,
        )

    instance_id = _create_and_start(
        db,
        workflow_version_id=int(row["workflow_version_id"]),
        context=context,
        study_row_id=study_row_id,
        pipeline_profile_id=row.get("pipeline_profile_id"),
        assay_procedure_id=row.get("assay_procedure_id"),
        site_id=row.get("site_id"),
        storage_profile_id=row.get("storage_profile_id"),
    )
    return {
        "request_id": int(row.get("request_id") or row.get("id")),
        "instance_id": instance_id,
        "stage": stage,
        "workflow_version_id": int(row["workflow_version_id"]),
    }


def drain_requests(
    db: Any,
    *,
    claimed_by: Optional[str] = None,
    lease_seconds: int = 600,
    limit: int = 1,
) -> list[Dict[str, Any]]:
    owner = claimed_by or f"methyl-study-start@{socket.gethostname()}"
    results: list[Dict[str, Any]] = []
    for _ in range(max(1, limit)):
        row = _claim(db, owner, lease_seconds)
        if not row:
            break
        request_id = int(row.get("request_id") or row.get("id"))
        try:
            payload = process_one_request(db, row)
            _complete(db, request_id, int(payload["instance_id"]))
            results.append(payload)
        except Exception as exc:
            logger.exception("study start request %s failed", request_id)
            try:
                _fail(db, request_id, str(exc))
            except Exception:
                logger.exception("failed to mark request %s as failed", request_id)
            results.append(
                {
                    "request_id": request_id,
                    "error": str(exc),
                    "status": "failed",
                }
            )
    return results
