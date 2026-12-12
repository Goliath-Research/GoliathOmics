"""HTTP client for the workflow middle-tier REST API (contracts/openapi.yaml)."""

from __future__ import annotations

import json
import logging
import os
import ssl
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from methyl_domain.coded_ids import validate_patient_code, validate_storage_object_key
from methyl_domain.egress_policy import (
    EgressPolicy,
    to_code_relative_path,
    validate_on_prem_worker_startup,
)
from methyl_domain.platform_storage import validate_tls_endpoint_url

from .platform_env import resolve_api_base, resolve_arc_env_path

logger = logging.getLogger(__name__)

WORKER_IDENTITY_HEADER = "X-Goliath-Worker-Token"


@dataclass(frozen=True)
class TaskClaim:
    """One claimed READY task from POST /workers/tasks/request."""

    node_execution_id: int
    workflow_instance_id: int
    action_name: str
    capability: str
    input_json: Dict[str, Any]
    node_key: str = ""
    attempt_no: int = 1
    iteration_no: int = 0


@dataclass(frozen=True)
class WorkerControlAck:
    """Fleet control echoed from claim/heartbeat (wf.worker.desired_state)."""

    desired_state: str = "ACTIVE"
    command: str = "NONE"  # NONE | DRAIN | STOP


@dataclass(frozen=True)
class TaskPollResult:
    """Idle or claimed poll from POST /workers/tasks/request."""

    claim: Optional[TaskClaim]
    control: WorkerControlAck = WorkerControlAck()


@dataclass(frozen=True)
class HeartbeatAck:
    rows_updated: int
    control: WorkerControlAck = WorkerControlAck()


@dataclass(frozen=True)
class SubmitAck:
    accepted: bool
    instance_status: str
    next_ready_count: int


def _normalize_pem(raw: str) -> str:
    text = raw.strip()
    if "\n" not in text and "\\n" in text:
        text = text.replace("\\n", "\n")
    if "-----BEGIN CERTIFICATE-----" not in text:
        raise RuntimeError("GOLIATH_GATEWAY_CA_PEM does not contain a PEM certificate")
    if not text.endswith("\n"):
        text += "\n"
    return text


def materialize_gateway_ca_file() -> Optional[str]:
    """Write GOLIATH_GATEWAY_CA_PEM to a file, or return GOLIATH_GATEWAY_CA_FILE.

    The returned file is an extra trust anchor for the gateway, loaded in
    addition to the system CA store.
    """
    pem = os.environ.get("GOLIATH_GATEWAY_CA_PEM", "")
    explicit = os.environ.get("GOLIATH_GATEWAY_CA_FILE", "").strip()
    if pem.strip():
        text = _normalize_pem(pem)
        if explicit:
            dest = Path(explicit)
        else:
            root = os.environ.get("GOLIATH_ROOT", "").strip()
            dest = Path(root) / "env" / "gateway-ca.pem" if root else Path("/etc/methyl/gateway-ca.pem")
        dest.parent.mkdir(parents=True, exist_ok=True)
        current = dest.read_text(encoding="utf-8") if dest.is_file() else ""
        if current != text:
            tmp = dest.with_name(dest.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            try:
                os.chmod(tmp, 0o644)
            except OSError as exc:
                logger.warning("chmod 0644 rejected for %s: %s", tmp, exc)
            tmp.replace(dest)
        return str(dest)
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise RuntimeError(f"GOLIATH_GATEWAY_CA_FILE is not a file: {explicit}")
        return str(path)
    return None


def gateway_ssl_context() -> ssl.SSLContext:
    """Default trust store plus the pinned gateway certificate, when one is set."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    extras: list[str] = []
    pinned = materialize_gateway_ca_file()
    if pinned:
        extras.append(pinned)
    for key in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        value = os.environ.get(key, "").strip()
        if value and value not in extras and Path(value).is_file():
            extras.append(value)
    for path in extras:
        try:
            ctx.load_verify_locations(cafile=path)
        except (OSError, ssl.SSLError) as exc:
            raise RuntimeError(f"gateway CA bundle is not a readable certificate file: {path}") from exc
    return ctx


def _load_arc_resource_id() -> Optional[str]:
    explicit = os.environ.get("ARC_RESOURCE_ID", "").strip()
    if explicit:
        return explicit
    arc_env = resolve_arc_env_path()
    if not arc_env.is_file():
        return None
    for line in arc_env.read_text(encoding="utf-8").splitlines():
        if line.startswith("ARC_RESOURCE_ID="):
            val = line.split("=", 1)[1].strip().strip('"').strip("'")
            return val or None
    return None


def _control_from_body(body: Dict[str, Any]) -> WorkerControlAck:
    return WorkerControlAck(
        desired_state=str(body.get("desired_state") or "ACTIVE"),
        command=str(body.get("command") or "NONE"),
    )


def _parse_expires_at_utc(raw: Any) -> Optional[datetime]:
    if raw is None or raw == "":
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _infer_message_kind_for_path(path: str) -> str:
    if path == "/workers/tasks/request":
        return "claim"
    if path.startswith("/workers/tasks/") and path.endswith("/submit"):
        return "result"
    if path.startswith("/workers/tasks/") and path.endswith("/fail"):
        return "fail_task"
    if path.startswith("/workers/tasks/") and path.endswith("/heartbeat"):
        return "heartbeat"
    if path in {"/workers/enroll", "/workers/session", "/workers/wakes/wait"}:
        return "enrollment"
    if path == "/workers/storage/audit":
        return "storage_audit"
    if path == "/workers/storage/credentials":
        return "storage_credentials"
    if path in {"/workers/storage/data-keys/issue", "/workers/storage/data-keys/release"}:
        return "storage_data_key"
    if path == "/workflows/instances":
        return "workflow_create"
    if path == "/workers/rollouts/report":
        return "rollout_report"
    if path == "/workers/deploy/report":
        return "deploy_report"
    if path == "/workers/logs/ship":
        return "log_shipping"
    return "unknown"


class WorkflowRestClient:
    """REST-only workflow worker client; no direct database access."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        timeout_seconds: float = 120.0,
        arc_resource_id: Optional[str] = None,
        egress_policy: Optional[EgressPolicy] = None,
    ) -> None:
        resolved = resolve_api_base() if base_url is None else validate_tls_endpoint_url(
            base_url, label="gateway API base"
        ).rstrip("/")
        self.base_url = resolved
        self.timeout_seconds = timeout_seconds
        self.arc_resource_id = arc_resource_id if arc_resource_id is not None else _load_arc_resource_id()
        resolved_policy = egress_policy if egress_policy is not None else EgressPolicy.from_env()
        validate_on_prem_worker_startup(
            os.environ,
            api_base=self.base_url,
            egress_policy=resolved_policy,
        )
        self.egress_policy = resolved_policy
        self._egress_local = threading.local()
        self._worker_id: Optional[int] = None
        self._identity_token: Optional[str] = None
        self._session_token: Optional[str] = None
        self._session_expires_at: Optional[datetime] = None
        self._session_opened_monotonic: Optional[float] = None

    def _post_checked_json(
        self,
        message_kind: str,
        path: str,
        payload: Dict[str, Any],
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Run O9 ``EgressPolicy.check`` before every outbound POST call."""
        self.egress_policy.check(message_kind, payload)
        self._egress_local.already_checked = True
        try:
            return self._post_json(path, payload, **kwargs)
        finally:
            self._egress_local.already_checked = False

    def _default_headers(self) -> Dict[str, str]:
        headers: Dict[str, str] = {}
        if self.arc_resource_id:
            headers["X-Arc-Resource-Id"] = self.arc_resource_id
        if self._session_token:
            headers["Authorization"] = f"Bearer {self._session_token}"
        if self._identity_token:
            headers[WORKER_IDENTITY_HEADER] = self._identity_token
        return headers

    def _request_json(
        self,
        path: str,
        *,
        method: str = "GET",
        payload: Optional[Dict[str, Any]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        include_authorization: bool = True,
    ) -> Dict[str, Any]:
        if method.upper() == "POST" and payload is not None and not getattr(self._egress_local, "already_checked", False):
            self.egress_policy.check(_infer_message_kind_for_path(path), payload)
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = self._default_headers()
        if not include_authorization:
            headers.pop("Authorization", None)
        if extra_headers:
            headers.update(extra_headers)
        if payload is not None:
            headers["Content-Type"] = "application/json"
        req = Request(url, data=data, headers=headers, method=method)
        try:
            if req.type == "https":
                response_cm = urlopen(req, timeout=self.timeout_seconds, context=gateway_ssl_context())
            else:
                response_cm = urlopen(req, timeout=self.timeout_seconds)
            with response_cm as resp:
                body = resp.read().decode("utf-8")
                if not body:
                    return {}
                return json.loads(body)
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            if exc.code == 403:
                raise RuntimeError(
                    f"HTTP 403 {path}: enroll refused (portal IP/key not preregistered). "
                    f"Fail closed — no SQL fallback. {detail}"
                ) from exc
            raise RuntimeError(f"HTTP {exc.code} {path}: {detail}") from exc
        except URLError as exc:
            hint = ""
            reason_text = str(getattr(exc, "reason", exc))
            if "CERTIFICATE_VERIFY_FAILED" in reason_text or "certificate verify failed" in reason_text:
                hint = (
                    " Trust the gateway certificate with GOLIATH_GATEWAY_CA_FILE or "
                    "GOLIATH_GATEWAY_CA_PEM (the RunPod secret of that name)."
                )
            raise RuntimeError(f"Request failed {path}: {exc}.{hint}") from exc

    def _post_json(self, path: str, payload: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
        return self._request_json(path, method="POST", payload=payload, **kwargs)

    def _get_json(self, path: str) -> Dict[str, Any]:
        return self._request_json(path, method="GET")

    def open_session(self, identity_token: str) -> Dict[str, Any]:
        """POST /workers/session — bearer session from the enrollment identity token."""
        # Identity header only. A leftover Authorization bearer is rejected
        # before the gateway reads X-Goliath-Worker-Token, so reopen would fail.
        # Drop it on this request only; clearing the shared token races the
        # heartbeat thread with submit/fail.
        headers = {WORKER_IDENTITY_HEADER: identity_token}
        body = self._post_checked_json(
            "enrollment",
            "/workers/session",
            {},
            extra_headers=headers,
            include_authorization=False,
        )
        self._identity_token = identity_token
        self._session_token = str(body.get("session_token") or "")
        if body.get("worker_id") is not None:
            self._worker_id = int(body["worker_id"])
        self._session_expires_at = _parse_expires_at_utc(body.get("expires_at_utc"))
        self._session_opened_monotonic = time.monotonic()
        if not self._session_token:
            raise RuntimeError("worker session open returned no session_token")
        return body

    def session_opened_monotonic(self) -> Optional[float]:
        return self._session_opened_monotonic

    def enroll(
        self,
        cluster_key: str,
        external_worker_key: str,
        *,
        capabilities: Optional[list[Any]] = None,
        arc_resource_id: Optional[str] = None,
        open_session: bool = True,
    ) -> Dict[str, Any]:
        """POST /workers/enroll — mint worker_id + identity token from portal IP allowlist."""
        payload: Dict[str, Any] = {
            "cluster_key": cluster_key,
            "external_worker_key": external_worker_key,
        }
        if capabilities is not None:
            payload["capabilities"] = capabilities
        rid = arc_resource_id if arc_resource_id is not None else self.arc_resource_id
        if rid:
            payload["arc_resource_id"] = rid
        body = self._post_checked_json("enrollment", "/workers/enroll", payload)
        self._worker_id = int(body["worker_id"])
        identity = str(body.get("worker_token") or "")
        self._identity_token = identity
        if open_session and identity:
            self.open_session(identity)
        return body

    def _require_worker_id(self) -> int:
        if self._worker_id is None:
            raise RuntimeError("worker_id unset; enroll or open_session first")
        return self._worker_id

    def _ensure_worker_session(self, identity_token: Optional[str] = None) -> None:
        if identity_token:
            if self._session_token and self._identity_token == identity_token:
                return
            self.open_session(identity_token)
            return
        if not self._session_token or not self._identity_token:
            raise RuntimeError("worker session not open; call enroll or open_session")

    def session_expires_at(self) -> Optional[datetime]:
        return self._session_expires_at

    def request_task(
        self,
        worker_id: Optional[int] = None,
        identity_token: Optional[str] = None,
        capability: Optional[str] = None,
        *,
        max_lease_seconds: Optional[int] = None,
    ) -> TaskPollResult:
        wid = worker_id if worker_id is not None else self._require_worker_id()
        self._ensure_worker_session(identity_token)
        payload: Dict[str, Any] = {
            "worker_id": wid,
            "max_lease_seconds": max_lease_seconds
            or int(os.environ.get("WORKER_LEASE_SECONDS", "300")),
        }
        if capability:
            payload["capability"] = capability

        body = self._post_checked_json("claim", "/workers/tasks/request", payload)
        control = _control_from_body(body)
        if not body.get("has_task") or body.get("node_execution_id") in (None, ""):
            return TaskPollResult(claim=None, control=control)

        inp = body.get("input_json") or {}
        if isinstance(inp, str):
            inp = json.loads(inp) if inp else {}

        claim = TaskClaim(
            node_execution_id=int(body["node_execution_id"]),
            workflow_instance_id=int(body.get("workflow_instance_id") or 0),
            action_name=str(body.get("action_name") or ""),
            capability=str(body.get("capability") or ""),
            input_json=inp,
            node_key=str(body.get("node_key") or ""),
            attempt_no=int(body.get("attempt_no") or 1),
            iteration_no=int(body.get("iteration_no") or 0),
        )
        return TaskPollResult(claim=claim, control=control)

    def submit_result(
        self,
        node_execution_id: int,
        worker_id: int,
        identity_token: str,
        result_code: int,
        output_json: Optional[Dict[str, Any]] = None,
    ) -> SubmitAck:
        self._ensure_worker_session(identity_token)
        payload: Dict[str, Any] = {
            "worker_id": worker_id,
            "result_code": result_code,
        }
        if output_json is not None:
            payload["output_json"] = output_json

        body = self._post_checked_json("result", f"/workers/tasks/{node_execution_id}/submit", payload)
        return SubmitAck(
            accepted=bool(body.get("accepted", True)),
            instance_status=str(body.get("instance_status") or ""),
            next_ready_count=int(body.get("next_ready_count") or 0),
        )

    def wait_for_wake(
        self,
        worker_id: Optional[int] = None,
        identity_token: Optional[str] = None,
        *,
        timeout_seconds: float,
    ) -> bool:
        """POST /workers/wakes/wait: gateway long-poll for a wake hint.

        Same session auth as claim. Returns True when the gateway delivered a wake,
        False on idle timeout. A wake is only a hint; the caller still claims.
        """
        wid = worker_id if worker_id is not None else self._require_worker_id()
        self._ensure_worker_session(identity_token)
        payload: Dict[str, Any] = {"worker_id": wid, "timeout_seconds": float(timeout_seconds)}
        program_id = os.environ.get("WORKER_WAKE_PROGRAM_ID", "").strip()
        if program_id:
            payload["program_id"] = program_id
        body = self._post_checked_json("enrollment", "/workers/wakes/wait", payload)
        return isinstance(body.get("wake"), dict)

    def heartbeat(
        self,
        node_execution_id: int,
        worker_id: int,
        identity_token: str,
        *,
        extend_seconds: Optional[int] = None,
    ) -> HeartbeatAck:
        self._ensure_worker_session(identity_token)
        body = self._post_checked_json(
            "heartbeat",
            f"/workers/tasks/{node_execution_id}/heartbeat",
            {
                "worker_id": worker_id,
                "extend_seconds": extend_seconds
                or int(os.environ.get("WORKER_LEASE_SECONDS", "300")),
            },
        )
        return HeartbeatAck(
            rows_updated=int(body.get("rows_updated") or 0),
            control=_control_from_body(body),
        )

    def fail_task(
        self,
        node_execution_id: int,
        worker_id: int,
        identity_token: str,
        error_code: int,
        error_message: Optional[str] = None,
    ) -> None:
        self._ensure_worker_session(identity_token)
        payload: Dict[str, Any] = {
            "worker_id": worker_id,
            "error_code": error_code,
        }
        if error_message:
            payload["error_message"] = error_message
        self._post_checked_json("fail_task", f"/workers/tasks/{node_execution_id}/fail", payload)

    def create_workflow_instance(
        self,
        workflow_version_id: int,
        context_json: Optional[Dict[str, Any]] = None,
        *,
        start: bool = True,
    ) -> Dict[str, Any]:
        body = self._post_checked_json(
            "workflow_create",
            "/workflows/instances",
            {
                "workflow_version_id": workflow_version_id,
                "context_json": context_json or {},
                "start": start,
            },
        )
        return body

    def get_workflow_instance(self, instance_id: int) -> Dict[str, Any]:
        return self._get_json(f"/workflows/instances/{instance_id}")

    def request_storage_credentials(
        self,
        *,
        worker_id: int,
        identity_token: str,
        storage_endpoint_name: str,
        node_execution_id: int,
    ) -> Dict[str, Any]:
        """Request a short-lived storage credential grant via GoliathApp G2 (HIPAA S3)."""
        self._ensure_worker_session(identity_token)
        payload: Dict[str, Any] = {
            "worker_id": int(worker_id),
            "storage_endpoint_name": str(storage_endpoint_name).strip(),
            "node_execution_id": int(node_execution_id),
        }
        return self._post_checked_json(
            "storage_credentials", "/workers/storage/credentials", payload
        )

    def issue_storage_data_key(
        self,
        *,
        worker_id: int,
        identity_token: str,
        storage_endpoint_name: str,
        object_key: str,
        node_execution_id: int,
        subject_ref: str,
    ) -> Dict[str, Any]:
        """Issue a lease-bound storage_object DEK via GoliathApp G3 (HIPAA S4).

        ``subject_ref`` must be a validated patient/subject code (never an identifier).
        """
        validated_key = validate_storage_object_key(object_key)
        validated_subject = validate_patient_code(subject_ref)
        self._ensure_worker_session(identity_token)
        payload: Dict[str, Any] = {
            "worker_id": int(worker_id),
            "storage_endpoint_name": str(storage_endpoint_name).strip(),
            "object_key": validated_key,
            "node_execution_id": int(node_execution_id),
            "subject_ref": validated_subject,
        }
        return self._post_checked_json(
            "storage_data_key", "/workers/storage/data-keys/issue", payload
        )

    def release_storage_data_key(
        self,
        *,
        worker_id: int,
        identity_token: str,
        data_key_id: str,
        storage_endpoint_name: str,
        object_key: str,
        node_execution_id: int,
    ) -> Dict[str, Any]:
        """Release a lease-bound storage_object DEK via GoliathApp G3 (HIPAA S4)."""
        validated_key = validate_storage_object_key(object_key)
        self._ensure_worker_session(identity_token)
        payload: Dict[str, Any] = {
            "worker_id": int(worker_id),
            "data_key_id": str(data_key_id).strip(),
            "storage_endpoint_name": str(storage_endpoint_name).strip(),
            "object_key": validated_key,
            "node_execution_id": int(node_execution_id),
        }
        return self._post_checked_json(
            "storage_data_key", "/workers/storage/data-keys/release", payload
        )

    def report_storage_access_audit(
        self,
        *,
        worker_id: int,
        identity_token: str,
        bucket_or_container: str,
        object_key: str,
        operation: str,
        provider: str,
        bytes_transferred: Optional[int] = None,
        node_execution_id: Optional[int] = None,
        storage_endpoint_name: Optional[str] = None,
        correlation_id: Optional[str] = None,
        content_sha256: Optional[str] = None,
        object_version_id: Optional[str] = None,
        outcome: Optional[str] = None,
        error_code: Optional[str] = None,
        workflow_instance_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Report a storage access event to ``POST /v1/workers/storage/audit`` (Guardrail 9, O5, S3).

        Refuses any ``object_key`` that does not conform to ``<study code>/<UUID v4>.<kind>``
        so an identifier can never become permanent in ``portal.storage_access_audit``.
        """
        validated_key = validate_storage_object_key(object_key)
        self._ensure_worker_session(identity_token)
        payload: Dict[str, Any] = {
            "worker_id": worker_id,
            "provider": provider,
            "bucket_or_container": bucket_or_container,
            "object_key": validated_key,
            "operation": operation,
            "occurred_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        if storage_endpoint_name is not None:
            payload["storage_endpoint_name"] = str(storage_endpoint_name)
        if bytes_transferred is not None:
            payload["bytes_transferred"] = int(bytes_transferred)
        if node_execution_id is not None:
            payload["node_execution_id"] = int(node_execution_id)
        if workflow_instance_id is not None:
            payload["workflow_instance_id"] = int(workflow_instance_id)
        if correlation_id is not None:
            payload["correlation_id"] = str(correlation_id)
        if content_sha256 is not None:
            payload["content_sha256"] = str(content_sha256).lower()
        if object_version_id is not None:
            payload["object_version_id"] = str(object_version_id)
        if outcome is not None:
            payload["outcome"] = str(outcome)
        if error_code is not None:
            payload["error_code"] = str(error_code)
        return self._post_checked_json("storage_audit", "/workers/storage/audit", payload)

    def report_rollout(
        self,
        *,
        worker_id: int,
        identity_token: str,
        rollout_id: str,
        release_tag: str,
        status: str,
        code_path: str | Path,
        metrics: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Report rollout progress using code-relative paths only (O9)."""
        self._ensure_worker_session(identity_token)
        rel_path = to_code_relative_path(code_path) if isinstance(code_path, Path) else code_path
        payload: Dict[str, Any] = {
            "worker_id": worker_id,
            "rollout_id": rollout_id,
            "release_tag": release_tag,
            "status": status,
            "code_path": rel_path,
            "recorded_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        if metrics is not None:
            payload["metrics"] = metrics
        return self._post_checked_json("rollout_report", "/workers/rollouts/report", payload)

    def report_deploy(
        self,
        *,
        worker_id: int,
        identity_token: str,
        deploy_id: str,
        release_tag: str,
        environment: str,
        status: str,
        code_path: str | Path,
    ) -> Dict[str, Any]:
        """Report deploy outcome using code-relative paths only (O9)."""
        self._ensure_worker_session(identity_token)
        rel_path = to_code_relative_path(code_path) if isinstance(code_path, Path) else code_path
        payload: Dict[str, Any] = {
            "worker_id": worker_id,
            "deploy_id": deploy_id,
            "release_tag": release_tag,
            "environment": environment,
            "status": status,
            "code_path": rel_path,
            "recorded_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        return self._post_checked_json("deploy_report", "/workers/deploy/report", payload)

    def ship_log(
        self,
        *,
        worker_id: int,
        identity_token: str,
        component: str,
        level: str,
        event_code: str,
        code_path: str | Path,
        fields: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Ship a structured worker log event using code-relative paths only (O9)."""
        self._ensure_worker_session(identity_token)
        rel_path = to_code_relative_path(code_path) if isinstance(code_path, Path) else code_path
        payload: Dict[str, Any] = {
            "worker_id": worker_id,
            "component": component,
            "level": level,
            "event_code": event_code,
            "code_path": rel_path,
            "recorded_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        if fields is not None:
            payload["fields"] = fields
        return self._post_checked_json("log_shipping", "/workers/logs/ship", payload)

    def list_actions(self) -> list[Dict[str, Any]]:
        body = self._get_json("/actions")
        return list(body.get("actions") or [])
