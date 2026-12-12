"""Unit tests for HIPAA O9 worker egress check (omics/EgressPolicy + client wiring)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from methyl_domain.egress_policy import (
    EgressBlockedError,
    EgressLedger,
    EgressPolicy,
    to_code_relative_path,
)
from methyl_worker.client import WorkflowRestClient


def _make_client(*, mode: str = "enforce") -> WorkflowRestClient:
    policy = EgressPolicy(mode=mode, ledger=EgressLedger())  # type: ignore[arg-type]
    client = WorkflowRestClient("https://gateway.example.com/v1", arc_resource_id="", egress_policy=policy)
    client._worker_id = 7
    client._identity_token = "tok-synth"
    client._session_token = "sess-synth"
    return client


def test_all_clean_outbound_client_calls_allowed_and_logged_content_free() -> None:
    client = _make_client(mode="enforce")
    uuid_key = "STUDY_ALPHA/11111111-2222-4333-8444-555555555555.h5"

    with patch.object(
        client,
        "_post_json",
        side_effect=[
            {"worker_id": 7, "worker_token": "tok-synth"},
            {"session_token": "sess-synth", "worker_id": 7},
            {"has_task": False},
            {"accepted": True, "instance_status": "RUNNING", "next_ready_count": 1},
            {},
            {"rows_updated": 1},
            {"wake": None},
            {"ok": True},
            {"ok": True},
            {"ok": True},
            {"ok": True},
            {"instance_id": 99},
        ],
    ):
        client.enroll("cluster-a", "worker-alpha", capabilities=["methyl-qc"])
        client.request_task(7, "tok-synth", capability="methyl-qc")
        client.submit_result(42, 7, "tok-synth", 0, {"status": "ok", "cpg_count": 500})
        client.fail_task(42, 7, "tok-synth", 500, "alignment_qc_failed")
        client.heartbeat(42, 7, "tok-synth", extend_seconds=300)
        client.wait_for_wake(7, "tok-synth", timeout_seconds=5.0)
        client.report_storage_access_audit(
            worker_id=7,
            identity_token="tok-synth",
            bucket_or_container="omics-results",
            object_key=uuid_key,
            operation="put",
            provider="s3",
            bytes_transferred=2048,
        )
        client.report_rollout(
            worker_id=7,
            identity_token="tok-synth",
            rollout_id="rel-alpha",
            release_tag="v1.2.3",
            status="healthy",
            code_path="workers/methyl_worker/runner.py",
        )
        client.report_deploy(
            worker_id=7,
            identity_token="tok-synth",
            deploy_id="dep-alpha",
            release_tag="v1.2.3",
            environment="staging",
            status="succeeded",
            code_path="workers/methyl_worker/client.py",
        )
        client.ship_log(
            worker_id=7,
            identity_token="tok-synth",
            component="methyl_worker",
            level="INFO",
            event_code="task_completed",
            code_path="workers/methyl_worker/runner.py",
            fields={"duration_ms": 140},
        )
        client.create_workflow_instance(12, {"study_code": "STUDY_ALPHA"})

    entries = client.egress_policy.ledger.entries
    assert len(entries) == 12
    kinds = {e.message_kind for e in entries}
    assert {
        "enrollment",
        "claim",
        "result",
        "fail_task",
        "heartbeat",
        "storage_audit",
        "rollout_report",
        "deploy_report",
        "log_shipping",
        "workflow_create",
    }.issubset(kinds)
    for entry in entries:
        assert entry.decision == "allowed"
        assert entry.rule_hit == "ok"
        assert len(entry.payload_sha256) == 64
        # Ledger entries hold NO payload content
        assert not hasattr(entry, "payload")


@pytest.mark.parametrize(
    ("bad_value", "expected_rule"),
    [
        ("Patient SSN 123-45-6789 failed", "deny_ssn_pattern"),
        ("Contact jane.doe@clinic.example", "deny_email_pattern"),
        ("Collected on 1982-04-19", "deny_full_date_pattern"),
        ("Call 555-867-5309 for follow-up", "deny_phone_pattern"),
        ("Doe, Jane had low coverage", "deny_name_pattern"),
        ("Mr. John Smith sample", "deny_name_pattern"),
        ("MRN 1234567 mismatch", "deny_mrn_digit_run"),
        ("Read failed at /home/clinic/raw/sample.fastq", "deny_absolute_path"),
        ("Crash in C:\\Users\\clinic\\raw.bam", "deny_absolute_path"),
        ("file:///mnt/data/sample.h5", "deny_absolute_path"),
        ("../../secret/map.json", "deny_path_traversal"),
    ],
)
def test_enforce_mode_blocks_planted_identifiers_and_paths_without_sending(
    bad_value: str,
    expected_rule: str,
) -> None:
    client = _make_client(mode="enforce")
    with patch.object(client, "_post_json") as mock_post:
        with pytest.raises(EgressBlockedError) as exc_info:
            client.fail_task(42, 7, "tok-synth", 500, bad_value)
        mock_post.assert_not_called()

    err = exc_info.value
    assert err.rule_hit == expected_rule
    assert err.message_kind == "fail_task"
    # Error message and ledger must NEVER echo the blocked PHI value
    assert bad_value not in str(err)
    entry = client.egress_policy.ledger.entries[-1]
    assert entry.decision == "blocked"
    assert entry.rule_hit == expected_rule
    assert bad_value not in repr(entry)


def test_enforce_mode_blocks_disallowed_nested_phi_key_in_submit_result() -> None:
    client = _make_client(mode="enforce")
    with patch.object(client, "_post_json") as mock_post:
        with pytest.raises(EgressBlockedError) as exc_info:
            client.submit_result(42, 7, "tok-synth", 0, {"patient_name": "ALPHA"})
        mock_post.assert_not_called()
    assert exc_info.value.rule_hit == "deny_disallowed_field_name"


def test_enforce_mode_blocks_absolute_path_in_rollout_deploy_and_logs() -> None:
    client = _make_client(mode="enforce")
    with patch.object(client, "_post_json") as mock_post:
        with pytest.raises(EgressBlockedError) as exc1:
            client.report_rollout(
                worker_id=7,
                identity_token="tok-synth",
                rollout_id="r1",
                release_tag="v1",
                status="ok",
                code_path="/home/ubuntu/repo/workers/methyl_worker/runner.py",
            )
        assert exc1.value.rule_hit == "deny_absolute_path"

        with pytest.raises(EgressBlockedError) as exc2:
            client.report_deploy(
                worker_id=7,
                identity_token="tok-synth",
                deploy_id="d1",
                release_tag="v1",
                environment="prod",
                status="ok",
                code_path="/tmp/deploy/script.py",
            )
        assert exc2.value.rule_hit == "deny_absolute_path"

        with pytest.raises(EgressBlockedError) as exc3:
            client.ship_log(
                worker_id=7,
                identity_token="tok-synth",
                component="worker",
                level="ERROR",
                event_code="io_err",
                code_path="/var/log/worker.log",
            )
        assert exc3.value.rule_hit == "deny_absolute_path"
        mock_post.assert_not_called()


def test_report_only_mode_records_would_block_and_allows_transmission() -> None:
    client = _make_client(mode="report_only")
    with patch.object(client, "_post_json", return_value={}) as mock_post:
        client.fail_task(42, 7, "tok-synth", 500, "Patient SSN 123-45-6789")
        mock_post.assert_called_once()

    entry = client.egress_policy.ledger.entries[-1]
    assert entry.decision == "would_block"
    assert entry.rule_hit == "deny_ssn_pattern"
    assert entry.policy_mode == "report_only"
    assert "123-45-6789" not in repr(entry)


def test_unknown_message_kind_and_extra_fields_blocked() -> None:
    policy = EgressPolicy(mode="enforce")
    with pytest.raises(EgressBlockedError) as exc1:
        policy.check("unregistered_kind", {"worker_id": 1})
    assert exc1.value.rule_hit == "disallowed_message_kind"

    with pytest.raises(EgressBlockedError) as exc2:
        policy.check("heartbeat", {"worker_id": 1, "extend_seconds": 60, "extra_field": "nope"})
    assert exc2.value.rule_hit == "disallowed_field"


def test_to_code_relative_path_helper() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    abs_file = repo_root / "workers" / "methyl_worker" / "client.py"
    assert to_code_relative_path(abs_file, repo_root=repo_root) == "workers/methyl_worker/client.py"
    assert to_code_relative_path("workers/methyl_worker/client.py") == "workers/methyl_worker/client.py"
    with pytest.raises(ValueError, match="Path traversal"):
        to_code_relative_path("../../etc/passwd")
