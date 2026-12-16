"""A hung protocol call must not consume the whole-task allowance."""

import json
import time
from types import SimpleNamespace

import pytest

from harness.trajectory_replay.catalog_runner import _run_remote_with_setup_recovery
from harness.trajectory_replay.public_webarena.executor import execute_steps
from harness.trajectory_replay.runtime_deadline import deadline_path, publish_deadline


def test_completed_nonportable_action_does_not_timeout_following_readiness(tmp_path, monkeypatch):
    from harness.trajectory_replay import remote_execution
    from tests.baselines.test_trajectory_replay_execution import _remote_task

    original = remote_execution.run_replay_task

    def task(**kwargs):
        actions = kwargs['row']['actions']
        kwargs['row'] = {**kwargs['row'], 'actions': [
            {**actions[0], 'timeout_ms': 80}, {**actions[0], 'timeout_ms': 80},
        ], 'readiness': [{'before_action': 2, 'input': {'action': 'wait', 'timeout_ms': 500}}]}
        call = remote_execution._execute_replay_call

        def execute(tool, action, **options):
            if action['action'] == 'wait':
                time.sleep(.15)
                return 'success', 'ready'
            return call(tool, action, **options)

        remote_execution._execute_replay_call = execute
        return original(**kwargs)

    monkeypatch.setattr(remote_execution, 'run_replay_task', task)
    task_dir = tmp_path / 'remote/task-7'
    outcome = _run_remote_with_setup_recovery(
        task_id=7, task_dir=task_dir, row={'task_id': 7, 'actions': []},
        task_timeout_ms=2000, runtime_metadata={}, remote_endpoint='http://browser.invalid',
        remote_headers={}, run_task=lambda: _remote_task(tmp_path, monkeypatch, 'pass')['outcome'],
    )
    assert outcome['status'] == 'pass', outcome


def run_hosted(task_dir, callback, actions):
    return _run_remote_with_setup_recovery(
        task_id=1, task_dir=task_dir, row={"task_id": 1, "actions": actions},
        task_timeout_ms=2000, runtime_metadata={},
        remote_endpoint="http://browser.invalid", remote_headers={}, run_task=callback,
    )


def test_hung_evaluate_stops_at_action_deadline_and_does_not_run_next_action(tmp_path):
    task_dir = tmp_path / "task-1"
    calls = tmp_path / "calls"
    actions = [{"action": "evaluate", "script": "() => new Promise(() => {})",
                "timeout_ms": 80}, {"action": "evaluate", "script": "() => 2"}]

    def callback():
        task_dir.mkdir()

        def evaluate(_script):
            calls.write_text("first action only", encoding="utf-8")
            time.sleep(10)

        def trace(records):
            active = records[-1]
            (task_dir / ".trace.partial.json").write_text(json.dumps(records), encoding="utf-8")
            if active["status"] == "running":
                publish_deadline(task_dir, f"action {active['index']} ({active['action']})",
                                 active["timeout_ms"])

        execute_steps(SimpleNamespace(evaluate=evaluate), actions, trace_observer=trace)

    started = time.monotonic()
    outcome = run_hosted(task_dir, callback, actions)
    assert time.monotonic() - started < 1
    assert outcome["status"] == "fail"
    assert outcome["runtime_poisoned"] is True
    assert "action 1 (evaluate)" in outcome["error"]
    assert "80 ms" in outcome["error"]
    assert outcome["duration_ms"] < 1000
    records = json.loads((task_dir / "trace.json").read_text(encoding="utf-8"))
    assert len(records) == 1
    assert records[0]["status"] == "fail"
    assert calls.read_text(encoding="utf-8") == "first action only"
    assert not deadline_path(task_dir).exists()


@pytest.mark.parametrize("phase", ["browser_session_setup", "evidence_finalization",
                                   "failure_evidence_capture", "browser_cleanup"])
def test_hung_non_action_phase_is_bounded(tmp_path, phase):
    task_dir = tmp_path / "task-1"

    def callback():
        task_dir.mkdir()
        publish_deadline(task_dir, phase, 80)
        time.sleep(10)

    started = time.monotonic()
    outcome = run_hosted(task_dir, callback, [])
    assert time.monotonic() - started < 1
    assert outcome["status"] == "fail"
    assert outcome["failure_stage"] == phase
    assert phase in outcome["error"]


def test_explicit_longer_action_budget_and_success_are_preserved(tmp_path):
    task_dir = tmp_path / "task-1"

    def callback():
        task_dir.mkdir()
        publish_deadline(task_dir, "action 1 (evaluate)", 300)
        time.sleep(0.1)
        return {"task_id": 1, "status": "pass", "score": 1}

    assert run_hosted(task_dir, callback, [])["status"] == "pass"
    assert not deadline_path(task_dir).exists()


def test_local_browser_hang_uses_the_same_action_deadline(tmp_path, monkeypatch):
    import threading

    from harness.trajectory_replay import catalog_runner

    stopped = threading.Event()
    process = SimpleNamespace(poll=lambda: None)
    monkeypatch.setattr(catalog_runner, "stop_browser", lambda _: stopped.set())
    task_dir = tmp_path / "task-1"

    def callback():
        task_dir.mkdir()
        publish_deadline(task_dir, "action 1 (evaluate)", 80)
        assert stopped.wait(1)
        return {"task_id": 1, "status": "fail"}

    started = time.monotonic()
    result, _ = catalog_runner._run_with_setup_recovery(
        task_id=1, task_dir=task_dir, process=process,
        restart_browser=lambda _: process, run_task=callback,
        row={"task_id": 1, "actions": []}, task_timeout_ms=2000,
    )
    assert time.monotonic() - started < 1
    assert "80 ms" in result["error"]
    assert result["runtime_poisoned"] is True


def test_phase_transitions_share_one_whole_task_budget(tmp_path):
    """Starting cleanup cannot grant a fresh task allowance."""
    task_dir = tmp_path / "task-1"

    def callback():
        task_dir.mkdir()
        publish_deadline(task_dir, "browser_session_setup", 180)
        time.sleep(0.11)
        publish_deadline(task_dir, "browser_cleanup", 180)
        time.sleep(1)
        return {"task_id": 1, "status": "pass"}

    started = time.monotonic()
    outcome = _run_remote_with_setup_recovery(
        task_id=1, task_dir=task_dir, row={"task_id": 1, "actions": []},
        task_timeout_ms=180, runtime_metadata={},
        remote_endpoint="http://browser.invalid", remote_headers={}, run_task=callback,
    )
    assert 0.16 <= time.monotonic() - started < 0.6
    assert outcome["status"] == "fail"
    assert "180 ms" in outcome["error"]
    assert "task budget" in outcome["error"]


def test_session_and_cleanup_can_use_remaining_task_budget(tmp_path):
    """Non-action work completes when the combined work fits the task allowance."""
    task_dir = tmp_path / "task-1"

    def callback():
        task_dir.mkdir()
        publish_deadline(task_dir, "browser_session_setup", 300)
        time.sleep(0.08)
        publish_deadline(task_dir, "browser_cleanup", 300)
        time.sleep(0.08)
        return {"task_id": 1, "status": "pass"}

    outcome = _run_remote_with_setup_recovery(
        task_id=1, task_dir=task_dir, row={"task_id": 1, "actions": []},
        task_timeout_ms=300, runtime_metadata={},
        remote_endpoint="http://browser.invalid", remote_headers={}, run_task=callback,
    )
    assert outcome["status"] == "pass"


@pytest.mark.parametrize("whole_expired", [False, True])
def test_finished_action_can_remove_deadline_while_supervisor_reads(
    tmp_path, monkeypatch, whole_expired,
):
    from pathlib import Path

    from harness.trajectory_replay.runtime_deadline import (
        RuntimeDeadlineExceeded,
        check_deadline,
    )

    task_dir = tmp_path / "task-1"
    publish_deadline(task_dir, "action 1 (evaluate)", 1000)
    path = deadline_path(task_dir)
    original = Path.read_text

    def finish_action_before_read(self, *args, **kwargs):
        if self == path:
            self.unlink()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", finish_action_before_read)
    if whole_expired:
        with pytest.raises(RuntimeDeadlineExceeded, match="task_timeout"):
            check_deadline(task_dir, time.monotonic() - 3, 2000)
    else:
        check_deadline(task_dir, time.monotonic(), 2000)


def test_worker_crash_is_recorded_and_next_task_recovers_without_replay(tmp_path):
    import os

    from harness.trajectory_replay.catalog_runner import HostedBrowserBackend

    calls = tmp_path / "calls"

    def execute(frozen, *_args):
        task_id = frozen["task_id"]
        with calls.open("a", encoding="utf-8") as out:
            out.write(str(task_id) + "\n")
        if task_id == 1:
            task_dir = tmp_path / "task-1"
            task_dir.mkdir()
            (task_dir / ".trace.partial.json").write_text(json.dumps([{
                "index": 1, "action": "evaluate", "status": "running", "output": "",
            }]), encoding="utf-8")
            os._exit(9)
        return {"task_id": task_id, "status": "pass"}

    recovered = []
    backend = HostedBrowserBackend(
        output=tmp_path, task_timeout_ms=2000, endpoint="http://browser.invalid",
        headers={}, runtime_metadata={},
        bound_row=lambda row: {**row, "actions": []}, execute_task=execute,
        recover_runtime=lambda: recovered.append(True),
    )
    first = backend.run("kitesurf", {"task_id": 1}, 1)
    second = backend.run("kitesurf", {"task_id": 2}, 1)
    assert first["status"] == "fail" and first["infrastructure_error"] is True
    assert first["failure_stage"] == "runner_execution"
    assert second["status"] == "pass"
    assert calls.read_text(encoding="utf-8").splitlines() == ["1", "2"]
    assert recovered == [True]


def test_committed_pass_survives_worker_exit_before_ipc_delivery(tmp_path):
    import hashlib
    import os

    task_dir = tmp_path / "task-1"

    def callback():
        task_dir.mkdir()
        hashes = {}
        for kind, name in {"trace": "trace.json", "network_har": "network.har",
                           "actual_response": "actual_response.json",
                           "evaluation": "evaluation.json"}.items():
            content = b'{"status":"PASS","score":1}\n'
            (task_dir / name).write_bytes(content)
            hashes[kind] = hashlib.sha256(content).hexdigest()
        result = {"task_id": 1, "status": "pass", "score": 1, "duration_ms": 7,
                  "evidence_sha256": hashes}
        (task_dir / "result.json").write_text(json.dumps(result), encoding="utf-8")
        os._exit(9)

    result = run_hosted(task_dir, callback, [])
    assert result == json.loads((task_dir / "result.json").read_text(encoding="utf-8"))
    assert result["status"] == "pass" and result["duration_ms"] == 7


def test_default_action_budget_is_45_seconds_and_explicit_budget_is_preserved():
    records = []
    execute_steps(SimpleNamespace(evaluate=lambda script: "ok"), [
        {"action": "evaluate", "script": "() => 1"},
        {"action": "evaluate", "script": "() => 1", "timeout_ms": 60000},
    ], trace=records)
    assert [row["timeout_ms"] for row in records] == [45000, 60000]
