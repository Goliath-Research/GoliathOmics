"""Tests for poll loop."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from methyl_worker.action_execution import ActionExecutionResult
from methyl_worker.client import TaskClaim, TaskPollResult, WorkflowRestClient
from methyl_worker.runner import WorkerRunner
from methyl_worker.task_models.sample_prep_models import MarkFailedTaskOutput


def _mock_client() -> MagicMock:
    client = MagicMock(spec=WorkflowRestClient)
    client.session_expires_at.return_value = None
    client.session_opened_monotonic.return_value = 0.0
    return client


def test_run_once_no_task() -> None:
    client = _mock_client()
    client.request_task.return_value = TaskPollResult(claim=None)
    runner = WorkerRunner(client, 1, "tok", poll_seconds=0.01)
    assert runner.run_once() is False
    client.request_task.assert_called_once()


def test_run_once_processes_task() -> None:
    client = _mock_client()
    claim = TaskClaim(
        node_execution_id=99,
        workflow_instance_id=1,
        action_name="sample.qc_failed",
        capability="sample.mark-failed",
        input_json={"sampleId": "S1", "sampleDir": "/work/samples/S1"},
    )
    client.request_task.return_value = TaskPollResult(claim=claim)
    client.heartbeat.return_value = MagicMock(
        control=MagicMock(desired_state="ACTIVE", command="NONE")
    )
    runner = WorkerRunner(client, 1, "tok", poll_seconds=0.01, heartbeat_seconds=3600)

    with patch(
        "methyl_worker.runner.execute_task",
        return_value=ActionExecutionResult(
            result_code=0,
            output=MarkFailedTaskOutput(status="QC_FAILED", sampleId="S1"),
        ),
    ):
        assert runner.run_once() is True

    client.submit_result.assert_called_once()
    args = client.submit_result.call_args[0]
    assert args[0] == 99
    assert args[3] == 0


def test_run_once_fails_task_on_input_validation_error() -> None:
    client = _mock_client()
    claim = TaskClaim(
        node_execution_id=42,
        workflow_instance_id=1,
        action_name="pipeline.centroid",
        capability="methyl-centroid",
        input_json={"project": "demo"},
    )
    client.request_task.return_value = TaskPollResult(claim=claim)
    client.heartbeat.return_value = MagicMock(
        control=MagicMock(desired_state="ACTIVE", command="NONE")
    )
    runner = WorkerRunner(client, 1, "tok", poll_seconds=0.01, heartbeat_seconds=3600)

    assert runner.run_once() is True

    client.fail_task.assert_called_once()
    args, kwargs = client.fail_task.call_args
    assert args[0] == 42
    assert args[3] == -3
    assert len(args) == 4
    assert not kwargs.get("error_message")
    client.submit_result.assert_not_called()


def test_run_once_unhandled_exception_uses_fail_task_with_code_only() -> None:
    client = _mock_client()
    claim = TaskClaim(
        node_execution_id=77,
        workflow_instance_id=1,
        action_name="sample.qc_failed",
        capability="sample.mark-failed",
        input_json={"sampleId": "TST-0000-0001", "sampleDir": "/work/samples/TST-0000-0001"},
    )
    client.request_task.return_value = TaskPollResult(claim=claim)
    client.heartbeat.return_value = MagicMock(
        control=MagicMock(desired_state="ACTIVE", command="NONE")
    )
    runner = WorkerRunner(client, 1, "tok", poll_seconds=0.01, heartbeat_seconds=3600)

    with patch(
        "methyl_worker.runner.execute_task",
        side_effect=RuntimeError("unhandled failure for TST-PLANTED-NAME"),
    ):
        assert runner.run_once() is True

    client.fail_task.assert_called_once()
    args, kwargs = client.fail_task.call_args
    assert args == (77, 1, "tok", -1)
    assert not kwargs.get("error_message")
    assert "TST-PLANTED-NAME" not in repr((args, kwargs))
    client.submit_result.assert_not_called()


def test_run_once_validation_and_stop_omit_exception_detail() -> None:
    from methyl_worker.execution_handle import WorkerStoppedError
    from methyl_worker.task_validation import TaskValidationError

    for err, expected_code in (
        (
            TaskValidationError(
                "bad field TST-PLANTED-NAME",
                direction="output",
                action_name="sample.qc_failed",
            ),
            -3,
        ),
        (WorkerStoppedError("operator stop TST-PLANTED-NAME"), -6),
    ):
        client = _mock_client()
        claim = TaskClaim(
            node_execution_id=88,
            workflow_instance_id=1,
            action_name="sample.qc_failed",
            capability="sample.mark-failed",
            input_json={"sampleId": "TST-0000-0001", "sampleDir": "/work/samples/TST-0000-0001"},
        )
        client.request_task.return_value = TaskPollResult(claim=claim)
        client.heartbeat.return_value = MagicMock(
            control=MagicMock(desired_state="ACTIVE", command="NONE")
        )
        runner = WorkerRunner(client, 1, "tok", poll_seconds=0.01, heartbeat_seconds=3600)
        with (
            patch("methyl_worker.runner.validate_task_input"),
            patch("methyl_worker.runner.execute_task", side_effect=err),
        ):
            assert runner.run_once() is True
        client.fail_task.assert_called_once()
        args, kwargs = client.fail_task.call_args
        assert args == (88, 1, "tok", expected_code)
        assert not kwargs.get("error_message")
        assert "TST-PLANTED-NAME" not in repr((args, kwargs))
        client.submit_result.assert_not_called()
