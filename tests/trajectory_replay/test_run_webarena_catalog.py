from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.environments.browser import BROWSERS
from harness.environments.webarena.topology import TRUSTED_RECORDED_HOSTS
from harness.record_io import canonical_json_sha256, file_sha256
from harness.trajectory_replay import catalog_runner
from harness.trajectory_replay.catalog_binding import rebind_catalog
from harness.trajectory_replay.catalog_contracts import (
    apply_action_overrides,
    catalog_action_overrides,
    completed_task_ids,
    load_action_overrides,
    load_catalog_inputs,
    row_source_sites,
)
from harness.trajectory_replay.catalog_runner import (
    _hosted_cdp_config,
    _load_task_selection,
    _recover_completed_attempts,
    _request_bridge_options,
    _run_remote_with_setup_recovery,
    _run_with_setup_recovery,
    _task_ids,
    _task_origins,
)
from harness.trajectory_replay.remote_execution import (
    _sanitize_remote_payload,
    finalize_interrupted_task,
    sanitize_remote_text,
)
from harness.trajectory_replay.remote_runtime import rebind_remote_calls

_REMOTE_RUNTIME = {
    "protocolVersion": "1.3",
    "product": "Chrome/145.0.0.0",
    "revision": "@kitesurf",
    "userAgent": "Kitesurf",
    "jsVersion": "14.5",
}
_REMOTE_ENDPOINT = (
    "wss://api.cloudflare.com/client/v4/accounts/private-account/"
    "browser-run/devtools/browser?browser=kitesurf"
)


@pytest.mark.parametrize('recovery_succeeds', [True, False])
def test_resumed_hosted_catalog_requires_recovery_before_dispatch(
    tmp_path, monkeypatch, recovery_succeeds,
):
    (tmp_path / 'progress.jsonl').write_text(json.dumps({
        'task_id': 1, 'status': 'fail', 'runtime_poisoned': True,
    }) + '\n', encoding='utf-8')
    events = []

    def recover():
        events.append('recover')
        if not recovery_succeeds:
            raise RuntimeError('restart failed')

    monkeypatch.setattr(catalog_runner, '_run_remote_with_setup_recovery',
                        lambda **kwargs: kwargs['run_task']())
    backend = catalog_runner.HostedBrowserBackend(
        output=tmp_path, task_timeout_ms=1000, endpoint=_REMOTE_ENDPOINT, headers={},
        runtime_metadata=_REMOTE_RUNTIME, bound_row=lambda frozen: frozen,
        execute_task=lambda *_: events.append('dispatch') or {'task_id': 2, 'status': 'pass'},
        recover_runtime=recover,
    )
    if recovery_succeeds:
        assert backend.run('', {'task_id': 2}, 0)['status'] == 'pass'
        assert events == ['recover', 'dispatch']
    else:
        with pytest.raises(RuntimeError, match='restart failed'):
            backend.run('', {'task_id': 2}, 0)
        assert events == ['recover']


def test_successful_startup_recovery_is_not_repeated(tmp_path, monkeypatch):
    (tmp_path / 'progress.jsonl').write_text(json.dumps({
        'task_id': 1, 'status': 'fail', 'runtime_poisoned': True,
    }) + '\n', encoding='utf-8')
    monkeypatch.setattr(catalog_runner, '_run_remote_with_setup_recovery',
                        lambda **kwargs: kwargs['run_task']())
    backend = catalog_runner.HostedBrowserBackend(
        output=tmp_path, task_timeout_ms=1000, endpoint=_REMOTE_ENDPOINT, headers={},
        runtime_metadata=_REMOTE_RUNTIME, bound_row=lambda frozen: frozen,
        execute_task=lambda *_: {'task_id': 2, 'status': 'pass'},
        recover_runtime=lambda: pytest.fail('startup recovery already used the sole budget'),
        runtime_recovered=True,
    )
    assert backend.run('', {'task_id': 2}, 0)['status'] == 'pass'


@pytest.mark.parametrize('collision', ['output', 'input', 'temporary', 'unrelated'])
def test_status_receipt_cannot_replace_inputs_or_evidence(tmp_path, monkeypatch, collision):
    import sys

    source = tmp_path / 'site-map.json'
    source.write_text('{"original":true}', encoding='utf-8')
    output = tmp_path / 'run'
    output.mkdir()
    receipt = tmp_path / 'status.json'
    if collision == 'output':
        receipt = output / 'inputs.json'
        receipt.write_text('original', encoding='utf-8')
    elif collision == 'input':
        receipt = source
    elif collision == 'temporary':
        source = receipt.with_suffix('.json.tmp')
        source.write_text('original', encoding='utf-8')
    else:
        receipt.write_text('{"unrelated":true}', encoding='utf-8')
    before = {path: path.read_bytes() for path in tmp_path.rglob('*') if path.is_file()}
    monkeypatch.setattr(sys, 'argv', ['catalog-run', '--site-map', str(source),
        '--site-reset-receipt', str(tmp_path / 'reset.json'),
        '--environment-profile', str(tmp_path / 'environment.json'),
        '--output', str(output), '--status-receipt', str(receipt)])
    monkeypatch.setattr(catalog_runner, '_execute_catalog',
                        lambda *_: pytest.fail('must reject before collection'))
    with pytest.raises(SystemExit):
        catalog_runner.main()
    assert all(path.read_bytes() == content for path, content in before.items())


@pytest.mark.parametrize("failure", [
    {"status": "candidate_setup_failure", "error": "service unavailable"},
    {"status": "fail", "runtime_poisoned": True, "error": "watchdog expired"},
])
def test_hosted_outage_preserves_failure_and_stops_remaining_tasks(
    monkeypatch, tmp_path, failure,
):
    from harness.trajectory_replay.core.runner import replay_attempts

    dispatched = []
    recorded = []
    monkeypatch.setattr(catalog_runner, "_run_remote_with_setup_recovery",
                        lambda **kwargs: kwargs["run_task"]())

    def execute(frozen, *_args):
        task_id = frozen["task_id"]
        dispatched.append(task_id)
        return {"task_id": task_id, **(failure if task_id == 2 else {"status": "pass"})}

    def backend():
        return catalog_runner.HostedBrowserBackend(
            output=tmp_path, task_timeout_ms=1000, endpoint=_REMOTE_ENDPOINT,
            headers={}, runtime_metadata=_REMOTE_RUNTIME,
            bound_row=lambda frozen: frozen, execute_task=execute,
        )

    tasks = [{"task_id": n} for n in [1, 2, 3, 4]]
    with pytest.raises(RuntimeError, match="Recover the hosted browser"):
        replay_attempts(tasks, ("kitesurf",), backend().run, max_retries=0,
                        record=recorded.append)
    assert dispatched == [1, 2]
    assert [row["task_id"] for row in recorded] == [1, 2]
    assert recorded[-1]["status"] == failure["status"]

    replay_attempts(tasks[2:], ("kitesurf",), backend().run, max_retries=0,
                    record=recorded.append)
    assert dispatched == [1, 2, 3, 4]
    assert [row["task_id"] for row in recorded] == [1, 2, 3, 4]


def test_hosted_ordinary_browser_failure_does_not_stop_collection(monkeypatch, tmp_path):
    from harness.trajectory_replay.core.runner import replay_attempts

    monkeypatch.setattr(catalog_runner, "_run_remote_with_setup_recovery",
                        lambda **kwargs: kwargs["run_task"]())
    recorded = []
    backend = catalog_runner.HostedBrowserBackend(
        output=tmp_path, task_timeout_ms=1000, endpoint=_REMOTE_ENDPOINT,
        headers={}, runtime_metadata=_REMOTE_RUNTIME, bound_row=lambda frozen: frozen,
        execute_task=lambda frozen, *_args: {
            "task_id": frozen["task_id"], "status": "fail", "runtime_poisoned": False,
            "error": "button did not navigate",
        },
    )
    replay_attempts([{"task_id": 1}, {"task_id": 2}], ("kitesurf",), backend.run,
                    max_retries=0, record=recorded.append)
    assert [row["task_id"] for row in recorded] == [1, 2]


def test_hosted_runtime_recovery_continues_without_replaying_a_measured_failure(
    monkeypatch, tmp_path,
):
    from harness.trajectory_replay.core.runner import replay_attempts

    dispatched, recovered, recorded = [], [], []
    monkeypatch.setattr(catalog_runner, "_run_remote_with_setup_recovery",
                        lambda **kwargs: kwargs["run_task"]())

    def execute(frozen, *_args):
        task_id = frozen["task_id"]
        dispatched.append(task_id)
        return {"task_id": task_id, "status": "fail" if task_id == 1 else "pass",
                "runtime_poisoned": task_id == 1}

    backend = catalog_runner.HostedBrowserBackend(
        output=tmp_path, task_timeout_ms=1000, endpoint=_REMOTE_ENDPOINT,
        headers={}, runtime_metadata=_REMOTE_RUNTIME, bound_row=lambda frozen: frozen,
        execute_task=execute, recover_runtime=lambda: recovered.append("recovered"),
    )
    replay_attempts([{"task_id": 1}, {"task_id": 2}], ("kitesurf",), backend.run,
                    max_retries=0, record=recorded.append)
    assert dispatched == [1, 2]
    assert recovered == ["recovered"]
    assert [row["status"] for row in recorded] == ["fail", "pass"]


def test_hosted_setup_recovery_recovers_the_service_before_repeating_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog_runner, "_run_forked_with_watchdog",
                        lambda callback, **_kwargs: callback())
    events = []
    def execute():
        events.append("connect")
        if len(events) == 1:
            raise ConnectionError("service unavailable")
        return {"task_id": 1, "status": "pass"}

    result = _run_remote_with_setup_recovery(
        task_id=1, task_dir=tmp_path / "task-1", row={"task_id": 1, "actions": []},
        task_timeout_ms=1000, runtime_metadata=_REMOTE_RUNTIME,
        remote_endpoint=_REMOTE_ENDPOINT, remote_headers={}, run_task=execute,
        recover_runtime=lambda: events.append("recover"),
    )
    assert events == ["connect", "recover", "connect"]
    assert result["status"] == "pass"


@pytest.mark.parametrize("status", ["401 Unauthorized", "403 Forbidden"])
def test_hosted_authorization_failure_never_restarts_or_retries(tmp_path, monkeypatch, status):
    calls = []

    def execute():
        calls.append("connect")
        raise RuntimeError(status)

    monkeypatch.setattr(catalog_runner, "_run_forked_with_watchdog",
                        lambda callback, **_kwargs: callback())
    with pytest.raises(PermissionError, match="authorization failed"):
        _run_remote_with_setup_recovery(
            task_id=1, task_dir=tmp_path / "task-1", row={"task_id": 1, "actions": []},
            task_timeout_ms=1000, runtime_metadata=_REMOTE_RUNTIME,
            remote_endpoint=_REMOTE_ENDPOINT, remote_headers={}, run_task=execute,
            recover_runtime=lambda: calls.append("restart"),
        )
    assert calls == ["connect"]


def test_http_ready_browser_still_waits_for_cdp_and_rejects_identity_drift(monkeypatch):
    calls = []

    def probe(*_args, **_kwargs):
        calls.append("probe")
        if len(calls) == 1:
            raise ConnectionError("CDP still starting")
        return _REMOTE_RUNTIME

    def recover(*, verify):
        assert verify(5) is False
        assert verify(5) is True

    monkeypatch.setattr(catalog_runner, "_probe_hosted_runtime", probe)
    assert catalog_runner._recover_hosted_runtime(
        recover, None, _REMOTE_ENDPOINT, {}, expected=_REMOTE_RUNTIME) == _REMOTE_RUNTIME
    with pytest.raises(ValueError, match="identity changed"):
        catalog_runner._recover_hosted_runtime(
            lambda *, verify: verify(5), None, _REMOTE_ENDPOINT, {},
            expected={"product": "a different browser"})


def test_environment_profile_reads_named_routing_only_for_engines_that_use_it(tmp_path) -> None:
    profile = tmp_path / "environment.json"
    env_file = tmp_path / "local.env"
    names = {"pattern": "DEMO_ROUTE_PATTERN", "address": "DEMO_ROUTE_ADDRESS"}
    profile.write_text(json.dumps({"host_overrides_env": names}), encoding="utf-8")
    with pytest.raises(ValueError, match="requires DEMO_ROUTE_ADDRESS, DEMO_ROUTE_PATTERN in the"):
        catalog_runner._load_environment_profile(profile, "chromium", env_file)
    env_file.write_text("DEMO_ROUTE_PATTERN=*.dev.example.test\n", encoding="utf-8")

    assert "host_overrides" not in catalog_runner._load_environment_profile(
        profile, "moli", env_file
    )
    with pytest.raises(ValueError, match="requires DEMO_ROUTE_ADDRESS in the environment or"):
        catalog_runner._load_environment_profile(profile, "chromium", env_file)

    env_file.write_text(
        "DEMO_ROUTE_PATTERN=*.dev.example.test\nDEMO_ROUTE_ADDRESS=192.0.2.142\n",
        encoding="utf-8"
    )
    resolved = catalog_runner._load_environment_profile(profile, "kitesurf", env_file)
    assert resolved["host_overrides"] == [
        {"pattern": "*.dev.example.test", "address": "192.0.2.142"}
    ]
    assert catalog_runner._host_resolver_rules(
        catalog_runner._load_environment_profile(profile, "chromium", env_file), "chromium"
    ) == "MAP *.dev.example.test 192.0.2.142"


def test_catalog_runner_selects_profile_host_overrides_only_for_kitesurf() -> None:
    origins = {"http://shop.test"}
    overrides = [{"pattern": "*.dev.example.test", "address": "192.0.2.142"}]
    profile = {"host_overrides": overrides}

    assert _request_bridge_options(profile, "kitesurf", origins) == {
        "request_bridge_origins": origins,
        "request_bridge_host_overrides": overrides,
    }
    assert _request_bridge_options(profile, "chromium", origins) == {
        "request_bridge_origins": None,
        "request_bridge_host_overrides": None,
    }
_REMOTE_HEADERS = {"Authorization": "Bearer private-token"}


def _run_argv(tmp_path: Path, output: str, *extra: str, binary: bool = True) -> list[str]:
    return [
        "run",
        *("--catalog", str(tmp_path / "catalog.json")),
        *("--portable-suite", str(tmp_path / "suite.json")),
        *("--site-map", str(tmp_path / "sites.json")),
        *("--site-reset-receipt", str(tmp_path / "receipt.json")),
        *("--environment-profile", str(tmp_path / "environment.json")),
        *("--backend", "playwright"),
        *(("--binary", str(tmp_path / "browser")) if binary else ()),
        *("--output", str(tmp_path / output)),
        *extra,
    ]


def test_task_ids_preserve_requested_official_order_and_reject_invalid_selection():
    assert _task_ids([3, 7, 11, 20], 7, 20) == [7, 11, 20]
    assert _task_ids([3, 7, 11, 20], None, None) == [3, 7, 11, 20]
    assert _task_ids([3, 7, 11, 20], None, None, [7, 20]) == [7, 20]
    for bounds in ((-1, 1), (2, 1), (0, 812)):
        with pytest.raises(ValueError, match="catalog"):
            _task_ids([0, 1, 2], *bounds)
    for selected in ([2, 1], [1, 1], [1, 4]):
        with pytest.raises(ValueError, match="task IDs"):
            _task_ids([0, 1, 2], None, None, selected)
    with pytest.raises(ValueError, match="cannot be combined"):
        _task_ids([0, 1, 2], 0, 2, [1])


def test_kitesurf_cdp_config_uses_official_endpoint_without_persisting_token(
    tmp_path: Path,
) -> None:
    credentials = tmp_path / ".env"
    credentials.write_text(
        "CLOUDFLARE_ACCOUNT_ID=account/id\nCLOUDFLARE_API_TOKEN=private-token\n",
        encoding="utf-8",
    )

    endpoint, headers, binding = _hosted_cdp_config(credentials, BROWSERS.get("kitesurf"))

    assert endpoint == (
        "wss://api.cloudflare.com/client/v4/accounts/account%2Fid/"
        "browser-run/devtools/browser?browser=kitesurf"
    )
    assert headers == {"Authorization": "Bearer private-token"}
    serialized = json.dumps(binding)
    assert binding["browser"] == "kitesurf"
    assert binding["protocol"] == "cdp"
    assert "private-token" not in serialized
    assert "account/id" not in serialized


def test_remote_errors_redact_endpoint_account_and_token() -> None:
    sanitized = sanitize_remote_text(
        f"connect {_REMOTE_ENDPOINT} with Bearer private-token failed",
        _REMOTE_ENDPOINT,
        _REMOTE_HEADERS,
    )
    assert "private-account" not in sanitized
    assert "private-token" not in sanitized
    assert sanitized.count("<remote-cdp-credential>") == 1
    evidence = _sanitize_remote_payload(
        {
            "trace": [
                {
                    "error": f"connect {_REMOTE_ENDPOINT}",
                    "result": "Authorization: Bearer private-token",
                }
            ]
        },
        _REMOTE_ENDPOINT,
        _REMOTE_HEADERS,
    )
    serialized = json.dumps(evidence)
    assert "private-account" not in serialized
    assert "private-token" not in serialized


def test_external_timeout_commits_the_active_action_and_hashes(tmp_path: Path) -> None:
    task_dir = tmp_path / "task-7"
    task_dir.mkdir()
    (task_dir / ".trace.partial.json").write_text(
        json.dumps(
            [
                {
                    "index": index,
                    "action": "navigate",
                    "arguments": {"action": "navigate", "url": "http://example.test/start"},
                    "status": status,
                    "duration_ms": 10,
                    "output": "ok",
                }
                for index, status in ((0, "pass"), (1, "success"))
            ]
            + [
                {
                    "index": 2,
                    "action": "navigate",
                    "arguments": {"action": "navigate", "url": "http://example.test"},
                    "status": "running",
                    "duration_ms": None,
                    "output": "",
                }
            ]
        ),
        encoding="utf-8",
    )
    row = {
        "task_id": 7,
        "actions": [{"action": "navigate", "url": "http://example.test"}],
        "omitted_diagnostic_observer_sha256": None,
    }

    result = finalize_interrupted_task(
        task_dir, row, duration_ms=360_000, task_timeout_ms=300_000
    )

    trace = json.loads((task_dir / "trace.json").read_text(encoding="utf-8"))
    assert trace[-1]["status"] == "fail"
    assert "action 2 (navigate)" in trace[-1]["error"]
    assert result["failure_stage"] == "browser_tool_execution"
    assert result["completed_actions"] == 2
    assert result["runtime_poisoned"] is True
    assert not (task_dir / ".trace.partial.json").exists()
    for kind, digest in result["evidence_sha256"].items():
        filename = {
            "trace": "trace.json",
            "readiness": "readiness.json",
            "outputs": "outputs.json",
        }[kind]
        assert file_sha256(task_dir / filename) == digest


def test_remote_setup_recovery_never_repeats_after_evidence_exists(tmp_path: Path) -> None:
    task_dir = tmp_path / "task-7"
    calls = tmp_path / "calls"

    def run_task():
        with calls.open("a", encoding="utf-8") as target:
            target.write("call\n")
        task_dir.mkdir()
        (task_dir / ".trace.partial.json").write_text(
            "raw hosted trace with private credentials", encoding="utf-8"
        )
        raise RuntimeError("browser action failed")

    result = _run_remote_with_setup_recovery(
        task_id=7,
        task_dir=task_dir,
        row={"task_id": 7, "actions": []},
        task_timeout_ms=1_000,
        runtime_metadata=_REMOTE_RUNTIME,
        remote_endpoint=_REMOTE_ENDPOINT,
        remote_headers=_REMOTE_HEADERS,
        run_task=run_task,
    )

    assert calls.read_text(encoding="utf-8").splitlines() == ["call"]
    assert result["status"] == "fail"
    assert result["infrastructure_error"] is True
    assert "browser action failed" in result["error"]
    assert not (task_dir / ".trace.partial.json").exists()
    assert (task_dir / ".trace.unparsed.json").is_file()


def test_remote_setup_recovery_retries_connection_before_evidence(tmp_path: Path) -> None:
    task_dir = tmp_path / "task-8"
    calls = tmp_path / "calls"

    def run_task():
        count = len(calls.read_text(encoding="utf-8").splitlines()) if calls.exists() else 0
        with calls.open("a", encoding="utf-8") as target:
            target.write("call\n")
        if count == 0:
            raise ConnectionError("provider handshake failed")
        return {"task_id": 8, "status": "fail"}

    result = _run_remote_with_setup_recovery(
        task_id=8,
        task_dir=task_dir,
        row={"task_id": 8, "actions": []},
        task_timeout_ms=1_000,
        runtime_metadata=_REMOTE_RUNTIME,
        remote_endpoint=_REMOTE_ENDPOINT,
        remote_headers=_REMOTE_HEADERS,
        run_task=run_task,
    )

    assert calls.read_text(encoding="utf-8").splitlines() == ["call", "call"]
    assert result == {"task_id": 8, "status": "fail"}


def test_remote_watchdog_commits_timeout_and_returns(tmp_path: Path) -> None:
    task_dir = tmp_path / "task-9"
    row = {
        "task_id": 9,
        "actions": [{"action": "evaluate", "script": "while(true){}"}],
    }

    def run_task():
        task_dir.mkdir()
        (task_dir / ".trace.partial.json").write_text(
            json.dumps(
                [
                    {
                        "index": 0,
                        "action": "navigate",
                        "arguments": {},
                        "status": "success",
                        "duration_ms": 1,
                        "output": (
                            f"connect {_REMOTE_ENDPOINT} with "
                            "Authorization: Bearer private-token"
                        ),
                    },
                    {
                        "index": 1,
                        "action": "evaluate",
                        "arguments": row["actions"][0],
                        "status": "running",
                        "duration_ms": None,
                        "output": "",
                    }
                ]
            ),
            encoding="utf-8",
        )
        time.sleep(10)

    outcome = _run_remote_with_setup_recovery(
        task_id=9,
        task_dir=task_dir,
        row=row,
        task_timeout_ms=50,
        runtime_metadata=_REMOTE_RUNTIME,
        remote_endpoint=_REMOTE_ENDPOINT,
        remote_headers=_REMOTE_HEADERS,
        run_task=run_task,
    )

    assert outcome["status"] == "fail"
    assert outcome["runtime_poisoned"] is True
    assert outcome["runtime_metadata"] == _REMOTE_RUNTIME
    assert outcome["error"].startswith("ExternalTaskTimeout:")
    assert json.loads((task_dir / "result.json").read_text(encoding="utf-8")) == outcome
    trace_text = (task_dir / "trace.json").read_text(encoding="utf-8")
    assert "private-account" not in trace_text
    assert "private-token" not in trace_text


def test_task_origins_excludes_unrelated_deployments() -> None:
    from webarena_verified.types.task import WebArenaSite

    task = type(
        "Task",
        (),
        {"sites": (WebArenaSite.GITLAB, WebArenaSite.WIKIPEDIA)},
    )()
    benchmark = type(
        "Benchmark",
        (),
        {"get_task": lambda self, task_id: task},
    )()
    sites = {
        WebArenaSite.GITLAB: "https://gitlab.example.test/root/path",
        WebArenaSite.WIKIPEDIA: "http://wikipedia.example.test",
        WebArenaSite.MAP: "http://unavailable-map.example.test",
    }

    assert _task_origins(benchmark, 17, sites) == {
        "https://gitlab.example.test",
        "http://wikipedia.example.test",
    }


def test_task_selection_is_schema_bound(tmp_path: Path):
    selection = tmp_path / "selection.json"
    selection.write_text(
        json.dumps({"schema": "lex_webarena_replay_selection/1", "task_ids": [1, 7]}),
        encoding="utf-8",
    )
    assert _load_task_selection(selection) == [1, 7]

    selection.write_text(json.dumps({"task_ids": [1, 7]}), encoding="utf-8")
    with pytest.raises(ValueError, match="contract"):
        _load_task_selection(selection)


class _FakeBrowserProcess:
    def __init__(self, returncode: int | None = None):
        self.returncode = returncode
        self.stopped = threading.Event()

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.returncode = -15
        self.stopped.set()

    def kill(self) -> None:
        self.returncode = -9
        self.stopped.set()

    def wait(self, timeout: int | None = None) -> int:
        assert self.stopped.wait(timeout)
        assert self.returncode is not None
        return self.returncode


def test_task_watchdog_kills_browser_commits_timeout_and_returns(tmp_path: Path) -> None:
    task_dir = tmp_path / "task-11"
    process = _FakeBrowserProcess()
    row = {
        "task_id": 11,
        "actions": [{"action": "evaluate", "script": "while(true){}"}],
    }

    def run_task() -> dict:
        task_dir.mkdir()
        (task_dir / ".trace.partial.json").write_text(
            json.dumps(
                [
                    {
                        "index": 0,
                        "action": "evaluate",
                        "arguments": row["actions"][0],
                        "status": "running",
                        "duration_ms": None,
                        "output": "",
                    }
                ]
            ),
            encoding="utf-8",
        )
        assert process.stopped.wait(1)
        return {"task_id": 11, "status": "fail", "error": "browser disconnected"}

    outcome, returned_process = _run_with_setup_recovery(
        task_id=11,
        task_dir=task_dir,
        process=process,
        restart_browser=lambda _current: _FakeBrowserProcess(),
        run_task=run_task,
        row=row,
        task_timeout_ms=20,
    )

    assert returned_process is process
    assert outcome["runtime_poisoned"] is True
    assert outcome["error"].startswith("ExternalTaskTimeout:")
    assert json.loads((task_dir / "result.json").read_text(encoding="utf-8")) == outcome
    assert json.loads((task_dir / "trace.json").read_text(encoding="utf-8"))[-1]["status"] == "fail"


def test_dead_browser_restarts_before_next_task_without_replaying_result(
    tmp_path: Path,
) -> None:
    process = _FakeBrowserProcess()
    calls: list[int] = []
    restarts: list[_FakeBrowserProcess] = []

    def restart(current: _FakeBrowserProcess) -> _FakeBrowserProcess:
        restarts.append(current)
        return _FakeBrowserProcess()

    def first_task() -> dict:
        calls.append(1)
        process.returncode = 1
        return {"task_id": 1, "status": "fail"}

    first, process = _run_with_setup_recovery(
        task_id=1,
        task_dir=tmp_path / "task-1",
        process=process,
        restart_browser=restart,
        run_task=first_task,
    )
    second, process = _run_with_setup_recovery(
        task_id=2,
        task_dir=tmp_path / "task-2",
        process=process,
        restart_browser=restart,
        run_task=lambda: calls.append(2) or {"task_id": 2, "status": "pass"},
    )

    assert first["status"] == "fail"
    assert second["status"] == "pass"
    assert calls == [1, 2]
    assert len(restarts) == 1
    assert process.poll() is None


def test_setup_disconnect_restarts_and_executes_candidate_once(tmp_path: Path) -> None:
    process = _FakeBrowserProcess()
    calls = 0
    restarts = 0

    def restart(current: _FakeBrowserProcess) -> _FakeBrowserProcess:
        nonlocal restarts
        restarts += 1
        return _FakeBrowserProcess()

    def run_task() -> dict:
        nonlocal calls
        calls += 1
        if calls == 1:
            process.returncode = 1
            raise ConnectionError("browser closed before session setup")
        return {"task_id": 7, "status": "fail"}

    outcome, _ = _run_with_setup_recovery(
        task_id=7,
        task_dir=tmp_path / "task-7",
        process=process,
        restart_browser=restart,
        run_task=run_task,
    )

    assert outcome == {"task_id": 7, "status": "fail"}
    assert calls == 2
    assert restarts == 1


def test_existing_task_evidence_prevents_setup_retry(tmp_path: Path) -> None:
    task_dir = tmp_path / "task-9"
    process = _FakeBrowserProcess()
    calls = 0
    restarts = 0

    def restart(current: _FakeBrowserProcess) -> _FakeBrowserProcess:
        nonlocal restarts
        restarts += 1
        return _FakeBrowserProcess()

    def run_task() -> dict:
        nonlocal calls
        calls += 1
        task_dir.mkdir()
        raise RuntimeError("unexpected failure after evidence began")

    outcome, _ = _run_with_setup_recovery(
        task_id=9,
        task_dir=task_dir,
        process=process,
        restart_browser=restart,
        run_task=run_task,
    )

    assert outcome["status"] == "candidate_setup_failure"
    assert "unexpected failure" in outcome["error"]
    assert calls == 1
    assert restarts == 0


def _write(path: Path, value: object) -> str:
    path.write_text(json.dumps(value) + "\n", encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _amendment(task_id: int, action_index: int, action: dict, updates: dict) -> dict:
    return {
        "task_id": task_id,
        "action_index": action_index,
        "precondition_action_sha256": canonical_json_sha256(action),
        "set": updates,
    }


def test_action_overrides_apply_supported_fields_without_mutating_sources() -> None:
    evaluate = {"action": "evaluate", "script": "return true;"}
    fill = {"action": "fill", "target": {"by": "css", "value": "input"}, "text": "x"}
    ref_click = {
        "action": "click", "selector": "button:visible", "replay_mode": "snapshot_ref_semantics"
    }
    wait = {"action": "wait", "selector": "div.message-success:visible", "timeout": 30_000}
    updates = [
        {"wait_for_selector_hidden": ".loading-mask"},
        {"script": "return false;", "script_mode": "function_body"},
        {"wait_for_enabled": True, "selector": "button", "force": True},
        {"selector": "div.message-success", "wait_state": "attached"},
    ]
    sources = [fill, evaluate, ref_click, wait]
    actions = apply_action_overrides(
        sources,
        [
            _amendment(7, index, action, update)
            for index, (action, update) in enumerate(zip(sources, updates, strict=True), 1)
        ],
        task_id=7,
    )
    assert actions == [{**old, **new} for old, new in zip(sources, updates, strict=True)]
    assert "wait_for_selector_hidden" not in fill
    assert "script_mode" not in evaluate


def test_action_overrides_reject_wrong_hash_unknown_field_and_bad_index() -> None:
    action = {"action": "evaluate", "script": "return true;"}
    wrong_hash = _amendment(9, 1, action, {"script_mode": "function_body"})
    wrong_hash["precondition_action_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="precondition"):
        apply_action_overrides([action], [wrong_hash], task_id=9)
    with pytest.raises(ValueError, match="invalid"):
        apply_action_overrides(
            [action], [_amendment(9, 1, action, {"task_specific_delay": 2})], task_id=9
        )
    with pytest.raises(ValueError, match="outside"):
        apply_action_overrides(
            [action], [_amendment(9, 2, action, {"script_mode": "function_body"})], task_id=9
        )
    fill = {"action": "fill", "text": "x"}
    with pytest.raises(ValueError, match="script fields require an evaluate action"):
        apply_action_overrides(
            [fill], [_amendment(9, 1, fill, {"script": "return true;"})], task_id=9
        )


@pytest.mark.parametrize("script", ["   ", "x" * (64 * 1024 + 1)])
def test_action_overrides_reject_invalid_replacement_scripts(script: str) -> None:
    action = {"action": "evaluate", "script": "return true;"}
    with pytest.raises(ValueError, match="script is invalid"):
        apply_action_overrides(
            [action], [_amendment(9, 1, action, {"script": script})], task_id=9
        )


@pytest.mark.parametrize(
    ("catalog", "row_source_sha256"),
    [
        ({}, None),
        ({"action_overrides_sha256": "invalid"}, "invalid"),
        ({"action_overrides_sha256": "A" * 64}, "A" * 64),
    ],
)
def test_row_action_overrides_require_valid_catalog_source_hash(
    catalog: dict, row_source_sha256: object
) -> None:
    action = {"action": "evaluate", "script": "return true;"}
    amendments = [_amendment(9, 1, action, {"script_mode": "function_body"})]
    row = {
        "task_id": 9,
        "action_overrides": {
            "schema": "lex_webarena_replay_action_overrides/1",
            "source_sha256": row_source_sha256,
            "amendments_sha256": canonical_json_sha256(amendments),
            "amendments": amendments,
        },
    }
    with pytest.raises(ValueError, match="provenance is invalid"):
        catalog_action_overrides(catalog, row)


def test_row_action_overrides_reject_empty_amendment_binding() -> None:
    source_sha256 = "a" * 64
    row = {
        "task_id": 9,
        "action_overrides": {
            "schema": "lex_webarena_replay_action_overrides/1",
            "source_sha256": source_sha256,
            "amendments_sha256": canonical_json_sha256([]),
            "amendments": [],
        },
    }
    with pytest.raises(ValueError, match="provenance changed"):
        catalog_action_overrides({"action_overrides_sha256": source_sha256}, row)


def test_external_action_overrides_reject_empty_amendment_binding(tmp_path: Path) -> None:
    path = tmp_path / "empty-overrides.json"
    _write(
        path,
        {"schema": "lex_webarena_replay_action_overrides/1", "amendments": []},
    )
    with pytest.raises(ValueError, match="at least one amendment"):
        load_action_overrides(path)


def _portable_inputs(tmp_path: Path, action: dict) -> tuple[Path, str, Path, str]:
    sites_path = tmp_path / "sites.json"
    sites_hash = _write(
        sites_path,
        {
            "schema": "lex_webarena_remote_sites/1",
            "sites": {
                "shopping": "https://shopping.example.test",
                "shopping_admin": "https://admin.example.test/admin",
                "reddit": "https://reddit.example.test",
                "gitlab": "https://gitlab.example.test",
            },
        },
    )
    suite_path = tmp_path / "suite.json"
    task = {
        "id": "webarena-0",
        "title": "Open page",
        "difficulty": "simple",
        "tags": ["webarena"],
        "trajectory": {"schema": "lex_browser_trajectory/1", "actions": [action]},
        "assertions": [],
        "evaluator": {"kind": "webarena_verified", "task_id": 0, "revision": 2},
        "environment": {"kind": "webarena_verified"},
        "ground_truth": {"oracle": "webarena_verified", "expected_actions": [action["action"]]},
        "source": {"url": "https://example.test"},
    }
    suite_hash = _write(suite_path, {"schema": "lex_browser_use_tasks/4", "tasks": [task]})
    return sites_path, sites_hash, suite_path, suite_hash


def test_catalog_requires_one_hash_bound_row_in_declared_order(tmp_path: Path) -> None:
    action = {"action": "navigate", "url": "https://example.test", "save_as": "page"}
    sites_path, sites_hash, suite_path, suite_hash = _portable_inputs(tmp_path, action)
    rows = [
        {
            "task_id": task_id,
            "mode": "portable" if task_id == 0 else "direct",
            "bound_calls_sha256": canonical_json_sha256([action]),
            **({} if task_id == 0 else {"source_actions": [action]}),
        }
        for task_id in range(3)
    ]
    catalog_path = tmp_path / "catalog.json"
    catalog = {
        "schema": "lex_webarena_full_replay_catalog/1",
        "task_ids": list(range(3)),
        "site_map_sha256": sites_hash,
        "portable_suite_sha256": suite_hash,
        "rows": rows,
    }
    _write(catalog_path, catalog)
    loaded, _sites, tasks = load_catalog_inputs(catalog_path, suite_path, sites_path)
    assert len(loaded["rows"]) == 3
    assert set(tasks) == {0}

    catalog["rows"][2]["recorded_response"] = {"status": "SUCCESS"}
    _write(catalog_path, catalog)
    with pytest.raises(ValueError, match="recorded answers"):
        load_catalog_inputs(catalog_path, suite_path, sites_path)


def test_catalog_binding_embeds_override_provenance_and_hashes_amended_actions(
    tmp_path: Path,
) -> None:
    portable_action = {"action": "fill", "target": {"by": "css", "value": "input"}, "text": "x"}
    direct_action = {"action": "evaluate", "script": "return true;"}
    sites_path, sites_hash, suite_path, suite_hash = _portable_inputs(tmp_path, portable_action)
    catalog_path = tmp_path / "catalog.json"
    _write(
        catalog_path,
        {
            "schema": "lex_webarena_replay_catalog/1",
            "task_ids": [0, 1],
            "site_map_sha256": sites_hash,
            "portable_suite_sha256": suite_hash,
            "rows": [
                {
                    "task_id": 0,
                    "mode": "portable",
                    "bound_calls_sha256": canonical_json_sha256([portable_action]),
                },
                {
                    "task_id": 1,
                    "mode": "direct",
                    "source_actions": [direct_action],
                    "bound_calls_sha256": canonical_json_sha256([direct_action]),
                },
            ],
        },
    )
    overrides_path = tmp_path / "overrides.json"
    _write(
        overrides_path,
        {
            "schema": "lex_webarena_replay_action_overrides/1",
            "amendments": [
                _amendment(0, 1, portable_action, {"wait_for_selector_hidden": ".loading-mask"}),
                _amendment(1, 1, direct_action, {"script_mode": "function_body"}),
            ],
        },
    )

    rebound = rebind_catalog(
        catalog_path, suite_path, sites_path, action_overrides_path=overrides_path
    )
    rows = {row["task_id"]: row for row in rebound["rows"]}
    assert rebound["action_overrides_sha256"] == file_sha256(overrides_path)
    assert rows[0]["bound_calls_sha256"] == canonical_json_sha256(
        [{**portable_action, "wait_for_selector_hidden": ".loading-mask"}]
    )
    assert rows[1]["bound_calls_sha256"] == canonical_json_sha256(
        [{**direct_action, "script_mode": "function_body"}]
    )
    assert rows[0]["action_overrides"]["source_sha256"] == file_sha256(overrides_path)

    rebound_path = tmp_path / "rebound.json"
    _write(rebound_path, rebound)
    loaded, _, _ = load_catalog_inputs(
        rebound_path, suite_path, sites_path, action_overrides_path=overrides_path
    )
    assert loaded["rows"] == rebound["rows"]

    for top_hash in ("missing", None, "invalid"):
        changed = json.loads(json.dumps(rebound))
        if top_hash == "missing":
            changed.pop("action_overrides_sha256")
        else:
            changed["action_overrides_sha256"] = top_hash
        _write(rebound_path, changed)
        with pytest.raises(ValueError, match="external action overrides source"):
            load_catalog_inputs(rebound_path, suite_path, sites_path)
        with pytest.raises(ValueError, match="not bound to the action overrides"):
            load_catalog_inputs(
                rebound_path,
                suite_path,
                sites_path,
                action_overrides_path=overrides_path,
            )

    _write(rebound_path, rebound)
    with pytest.raises(ValueError, match="rebind requires its external action overrides"):
        rebind_catalog(rebound_path, suite_path, sites_path)

    revised_overrides_path = tmp_path / "revised-overrides.json"
    _write(
        revised_overrides_path,
        {
            "schema": "lex_webarena_replay_action_overrides/1",
            "amendments": [
                _amendment(0, 1, portable_action, {"wait_for_selector_hidden": ".loading-mask"}),
                _amendment(1, 1, direct_action, {"script": "return false;"}),
            ],
        },
    )
    with pytest.raises(ValueError, match="differ from the predecessor"):
        rebind_catalog(
            rebound_path,
            suite_path,
            sites_path,
            action_overrides_path=revised_overrides_path,
        )
    revised = rebind_catalog(
        rebound_path,
        suite_path,
        sites_path,
        action_overrides_path=revised_overrides_path,
        revise_action_overrides=True,
    )
    assert revised["predecessor_catalog_sha256"] == file_sha256(rebound_path)
    assert revised["action_overrides_sha256"] == file_sha256(revised_overrides_path)
    assert revised["repairs"][-1] == {
        "kind": "action_override_revision",
        "predecessor_action_overrides_sha256": file_sha256(overrides_path),
        "action_overrides_sha256": file_sha256(revised_overrides_path),
        "task_ids": [0, 1],
    }
    revised_path = tmp_path / "revised-catalog.json"
    _write(revised_path, revised)
    load_catalog_inputs(
        revised_path,
        suite_path,
        sites_path,
        action_overrides_path=revised_overrides_path,
    )

    wrong_overrides_path = tmp_path / "wrong-overrides.json"
    wrong_overrides = json.loads(overrides_path.read_text(encoding="utf-8"))
    wrong_overrides["amendments"].reverse()
    _write(wrong_overrides_path, wrong_overrides)
    with pytest.raises(ValueError, match="not bound to the action overrides"):
        load_catalog_inputs(
            rebound_path,
            suite_path,
            sites_path,
            action_overrides_path=wrong_overrides_path,
        )


@pytest.mark.parametrize("top_hash", ["missing", None])
def test_runner_rejects_row_overrides_without_external_version_binding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, top_hash: object
) -> None:
    catalog = {"rows": [{"task_id": 9, "action_overrides": {"amendments": []}}]}
    if top_hash != "missing":
        catalog["action_overrides_sha256"] = top_hash
    monkeypatch.setattr(catalog_runner, "verify_webarena_runtime_source", lambda: None)
    monkeypatch.setattr(
        catalog_runner,
        "load_catalog_inputs",
        lambda *args, **kwargs: (catalog, {}, {}),
    )
    monkeypatch.setattr("sys.argv", _run_argv(tmp_path, "output"))
    with pytest.raises(ValueError, match="requires its versioned action overrides"):
        catalog_runner.main()


@pytest.mark.parametrize(
    ("restart_cause", "expected_calls"),
    [
        ("runtime_poisoned", [(1, 0), (2, 1)]),
        ("browser_exited", [(1, 0), (2, 1)]),
        ("setup_failure", [(1, 0), (1, 1), (2, 1)]),
    ],
)
def test_local_catalog_restart_replays_on_the_new_browser_endpoint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    restart_cause: str,
    expected_calls: list[tuple[int, int]],
) -> None:
    class Browser:
        def __init__(self) -> None:
            self.returncode = None

        def poll(self):
            return self.returncode

        def terminate(self) -> None:
            self.returncode = -15

        def wait(self, timeout=None):
            return self.returncode

    browsers: list[Browser] = []
    calls: list[tuple[int, str]] = []

    def start_local_browser(_args, _profile):
        browsers.append(Browser())
        return browsers[-1], f"http://127.0.0.1:{9000 + len(browsers) - 1}"

    def run_task(*, task_id, endpoint, **_kwargs):
        first_call = not calls
        calls.append((task_id, endpoint))
        if first_call and restart_cause == "setup_failure":
            raise RuntimeError("browser session did not start")
        if first_call and restart_cause == "browser_exited":
            browsers[-1].returncode = 1
        return {
            "task_id": task_id,
            "status": "pass",
            "runtime_poisoned": first_call and restart_cause == "runtime_poisoned",
        }

    catalog = {
        "task_ids": [1, 2],
        "rows": [{"task_id": 1, "mode": "recorded"}, {"task_id": 2, "mode": "recorded"}],
    }
    for name in ("catalog.json", "suite.json", "sites.json", "receipt.json", "environment.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    (tmp_path / "browser").write_text("{}", encoding="utf-8")
    for name, stub in {
        "verify_webarena_runtime_source": lambda: SimpleNamespace(revision="a" * 40),
        "load_catalog_inputs": lambda *args, **kwargs: (catalog, {}, {}),
        "validate_environment_preparation": lambda *args: None,
        "load_corrections": lambda: SimpleNamespace(source_sha256="b" * 64),
        "remote_benchmark": lambda sites: None,
        "_task_origins": lambda *args: set(),
        "_bound_catalog_row": lambda _catalog, frozen, *args: frozen,
        "start_local_browser": start_local_browser,
        "run_replay_task": run_task,
    }.items():
        monkeypatch.setattr(catalog_runner, name, stub)
    monkeypatch.setattr("sys.argv", _run_argv(tmp_path, "output"))

    prior_umask = os.umask(0o022)
    try:
        catalog_runner.main()
    finally:
        os.umask(prior_umask)

    assert calls == [(task_id, f"http://127.0.0.1:{9000 + run}") for task_id, run in expected_calls]
    assert len(browsers) == 2
    assert all(browser.poll() is not None for browser in browsers)


def test_rows_can_rebind_accepted_actions_from_distinct_source_deployments() -> None:
    from webarena_verified.types.task import WebArenaSite

    target = {WebArenaSite.SHOPPING: "https://new-shop.example.test"}
    actions = [{"action": "navigate", "url": "https://old-shop-a.example.test/product"}]
    row = {"source_site_urls": {"shopping": "https://old-shop-a.example.test"}}
    rebound = rebind_remote_calls(
        actions, target, set(TRUSTED_RECORDED_HOSTS), row_source_sites({}, row)
    )
    assert rebound[0]["url"] == "https://new-shop.example.test/product"

    actions_b = [{"action": "navigate", "url": "https://old-shop-b.example.test/product"}]
    row_b = {"source_site_urls": {"shopping": "https://old-shop-b.example.test"}}
    rebound_b = rebind_remote_calls(
        actions_b, target, set(TRUSTED_RECORDED_HOSTS), row_source_sites({}, row_b)
    )
    assert rebound_b == rebound


@pytest.mark.parametrize("native_fallback", [False, True])
def test_remote_task_passes_host_overrides_to_playwright_tool(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, native_fallback: bool
) -> None:
    from harness.trajectory_replay import playwright_tool, remote_execution

    observed = {}

    class StopConstruction(Exception):
        pass

    class Tool:
        def __init__(self, endpoint, **kwargs):
            observed.update({"endpoint": endpoint, **kwargs})
            raise StopConstruction

    class Benchmark:
        def get_task(self, task_id):
            assert task_id == 281
            return object()

    class Catalog:
        records = {}

    monkeypatch.setattr(playwright_tool, "PlaywrightReplayTool", Tool)
    overrides = [{"pattern": "*.dev.example.test", "address": "192.0.2.142"}]
    with pytest.raises(StopConstruction):
        remote_execution.run_replay_task(
            task_id=281,
            row={},
            benchmark=Benchmark(),
            endpoint=_REMOTE_ENDPOINT,
            output=tmp_path,
            run_id="host-override",
            origins=set(),
            sites={},
            catalog=Catalog(),
            backend="playwright",
            engine="kitesurf",
            cdp_headers={"Authorization": "Bearer secret"},
            request_bridge_origins={"http://shop.test"},
            request_bridge_host_overrides=overrides,
            request_bridge_native_fallback=native_fallback,
        )

    assert observed == {
        "endpoint": _REMOTE_ENDPOINT,
        "engine": "kitesurf",
        "headers": {"Authorization": "Bearer secret"},
        "request_bridge_origins": {"http://shop.test"},
        "request_bridge_host_overrides": overrides,
        **({"request_bridge_native_fallback": True} if native_fallback else {}),
    }


def test_progress_must_be_a_strict_execution_prefix(tmp_path: Path) -> None:
    progress = tmp_path / "progress.jsonl"
    progress.write_text('{"task_id":0}\n{"task_id":2}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="strict prefix"):
        completed_task_ids(progress, [0, 1, 2])


def test_resume_commits_finished_orphan_without_reexecuting(tmp_path: Path) -> None:
    progress = tmp_path / "progress.jsonl"
    task = tmp_path / "task-0"
    task.mkdir()
    trace = task / "trace.json"
    trace.write_text("[]\n", encoding="utf-8")
    row = {
        "task_id": 0,
        "status": "fail",
        "action_count": 1,
        "evidence_sha256": {"trace": hashlib.sha256(trace.read_bytes()).hexdigest()},
    }
    (task / "result.json").write_text(json.dumps(row), encoding="utf-8")

    assert _recover_completed_attempts(tmp_path, progress, [0, 1]) == {0}
    assert json.loads(progress.read_text(encoding="utf-8"))["task_id"] == 0


def test_resume_rejects_partial_orphan_instead_of_rerunning(tmp_path: Path) -> None:
    (tmp_path / "task-0").mkdir()
    with pytest.raises(ValueError, match="interrupted evidence"):
        _recover_completed_attempts(tmp_path, tmp_path / "progress.jsonl", [0])


def _catalog_run_inputs(
    monkeypatch, tmp_path: Path, output: str, engine: str, address: str,
    navigation_wait_until: str | None = None,
) -> dict:
    """Inspect input bindings without pretending the deliberately empty fake ran a task."""

    monkeypatch.setattr(
        catalog_runner,
        "verify_webarena_runtime_source",
        lambda: SimpleNamespace(revision="runtime"),
    )
    monkeypatch.setattr(
        catalog_runner,
        "load_catalog_inputs",
        lambda *args, **kwargs: ({"task_ids": [9], "rows": []}, {}, {}),
    )
    monkeypatch.setattr(catalog_runner, "validate_environment_preparation", lambda *args: None)
    monkeypatch.setattr(
        catalog_runner, "load_corrections", lambda: SimpleNamespace(source_sha256="corrections")
    )
    monkeypatch.setattr(catalog_runner, "remote_benchmark", lambda sites: object())
    monkeypatch.setattr(
        "harness.trajectory_replay.report_inputs.replay_input_path",
        lambda path, current: path,
    )
    for name in ("catalog.json", "suite.json", "sites.json", "receipt.json", "browser"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    (tmp_path / "environment.json").write_text(
        json.dumps(
            {
                "host_overrides_env": {
                    "pattern": "WEBARENA_HOST_OVERRIDE_PATTERN",
                    "address": "WEBARENA_HOST_OVERRIDE_ADDRESS",
                }
            }
        ),
        encoding="utf-8"
    )
    env_file = tmp_path / "local.env"
    env_file.write_text(
        "WEBARENA_HOST_OVERRIDE_PATTERN=*.dev.example.test\n"
        f"WEBARENA_HOST_OVERRIDE_ADDRESS={address}\n",
        encoding="utf-8"
    )
    monkeypatch.setattr(
        "sys.argv",
        _run_argv(
            tmp_path, output, "--engine", engine, "--credential-env-file", str(env_file),
            *(("--navigation-wait-until", navigation_wait_until)
              if navigation_wait_until is not None else ()),
        ),
    )
    with pytest.raises(RuntimeError, match="collection is incomplete"):
        catalog_runner.main()
    return json.loads((tmp_path / output / "inputs.json").read_text(encoding="utf-8"))


def test_run_inputs_bind_resolved_routing_and_stop_when_it_changes(monkeypatch, tmp_path) -> None:
    first = _catalog_run_inputs(monkeypatch, tmp_path, "run", "chromium", "192.0.2.142")
    overrides = [{"pattern": "*.dev.example.test", "address": "192.0.2.142"}]
    assert first["environment_host_overrides_sha256"] == hashlib.sha256(
        json.dumps(overrides, sort_keys=True).encode()
    ).hexdigest()
    assert "192.0.2.142" not in json.dumps(first)

    assert _catalog_run_inputs(monkeypatch, tmp_path, "run", "chromium", "192.0.2.142") == first
    with pytest.raises(ValueError, match="resumed run inputs changed"):
        _catalog_run_inputs(monkeypatch, tmp_path, "run", "chromium", "192.0.2.143")


def test_run_inputs_have_no_routing_binding_for_an_engine_without_overrides(
    monkeypatch, tmp_path
) -> None:
    inputs = _catalog_run_inputs(monkeypatch, tmp_path, "run", "moli", "192.0.2.142")
    assert "environment_host_overrides_sha256" not in inputs


def test_run_entry_stops_before_a_browser_starts_without_site_accounts(
    monkeypatch, tmp_path
) -> None:
    from webarena_verified.types.task import WebArenaSite

    from harness import env_file

    monkeypatch.setattr(env_file, "_repository_credentials_file", tmp_path / "absent.env")
    sites = {WebArenaSite.SHOPPING: "https://shopping.remote.test"}
    monkeypatch.setattr(
        catalog_runner,
        "load_catalog_inputs",
        lambda *args, **kwargs: ({"task_ids": [9], "rows": []}, sites, {}),
    )
    monkeypatch.setattr(catalog_runner, "verify_webarena_runtime_source", lambda: SimpleNamespace())
    monkeypatch.setattr(catalog_runner, "validate_environment_preparation", lambda *args: None)
    monkeypatch.setattr(
        "harness.trajectory_replay.report_inputs.replay_input_path",
        lambda path, current: path,
    )
    (tmp_path / "environment.json").write_text("{}", encoding="utf-8")
    (tmp_path / "browser").write_text("", encoding="utf-8")
    monkeypatch.setattr(
        catalog_runner.subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("a browser started"),
    )
    monkeypatch.setattr("sys.argv", _run_argv(tmp_path, "run"))

    with pytest.raises(ValueError, match="WEBARENA_SHOPPING_PASSWORD"):
        catalog_runner.main()
    assert not (tmp_path / "run").exists()


def test_kitesurf_probe_runs_after_account_and_environment_checks(monkeypatch, tmp_path) -> None:
    from harness import env_file

    monkeypatch.setattr(env_file, "_repository_credentials_file", tmp_path / "absent.env")
    monkeypatch.setattr(catalog_runner, "verify_webarena_runtime_source", lambda: SimpleNamespace())
    monkeypatch.setattr(
        catalog_runner,
        "_probe_hosted_runtime",
        lambda *args: pytest.fail("the hosted browser was opened"),
    )
    local = tmp_path / "local.env"
    local.write_text(
        "CLOUDFLARE_ACCOUNT_ID=synthetic-account\nCLOUDFLARE_API_TOKEN=synthetic-token\n",
        encoding="utf-8",
    )
    (tmp_path / "sites.json").write_text(
        json.dumps(
            {
                "schema": "lex_webarena_remote_sites/1",
                "sites": {
                    "gitlab": "https://gitlab.remote.test",
                    "map": "https://map.remote.test",
                    "reddit": "https://reddit.remote.test",
                    "shopping": "https://shopping.remote.test",
                    "shopping_admin": "https://admin.remote.test/admin",
                    "wikipedia": "https://wikipedia.remote.test",
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        _run_argv(
            tmp_path, "run", "--engine", "kitesurf", "--credential-env-file", str(local),
            binary=False,
        ),
    )

    with pytest.raises(ValueError, match="WEBARENA_[A-Z_]+_PASSWORD"):
        catalog_runner.main()


def test_navigation_policy_is_frozen_and_cannot_change_on_resume(monkeypatch, tmp_path):
    first = _catalog_run_inputs(monkeypatch, tmp_path, "run", "moli", "192.0.2.142", "load")
    assert first["navigation_wait_until"] == "load"
    assert _catalog_run_inputs(
        monkeypatch, tmp_path, "run", "moli", "192.0.2.142", "load"
    ) == first
    with pytest.raises(ValueError, match="resumed run inputs changed"):
        _catalog_run_inputs(monkeypatch, tmp_path, "run", "moli", "192.0.2.142", "domcontentloaded")


def test_default_navigation_policy_preserves_existing_run_bindings(monkeypatch, tmp_path):
    inputs = _catalog_run_inputs(monkeypatch, tmp_path, "run", "moli", "192.0.2.142")
    assert "navigation_wait_until" not in inputs


def test_navigation_policy_rejects_unsupported_backend_before_calls(monkeypatch, tmp_path):
    argv = _run_argv(tmp_path, "run", "--navigation-wait-until", "load")
    argv[argv.index("--backend") + 1] = "browsertool"
    monkeypatch.setattr("sys.argv", argv)
    monkeypatch.setattr(catalog_runner, "verify_webarena_runtime_source",
                        lambda: pytest.fail("runtime verification started"))
    with pytest.raises(SystemExit) as exc:
        catalog_runner.main()
    assert exc.value.code == 2
    assert not (tmp_path / "run").exists()


def test_pinned_kitesurf_deployment_uses_existing_cdp_backend_without_cloud_credentials(tmp_path):
    from harness.trajectory_replay.runtime_identity import runtime_identity

    endpoint = "ws://browser.internal.test:8787/devtools/browser"
    image = "ghcr.io/cloudflare/kitesurf@sha256:" + "a" * 64
    revision = "b" * 40
    values = {
        "KITESURF_CDP_ENDPOINT": endpoint,
        "KITESURF_IMAGE": image,
        "KITESURF_SOURCE_COMMIT": revision,
        "KITESURF_DEPLOYMENT_ID": "private-deployment",
        "KITESURF_JS_ENGINE": "boa",
    }
    credentials = tmp_path / ".env"
    credentials.write_text(
        "".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8"
    )
    actual_endpoint, headers, binding = _hosted_cdp_config(credentials, BROWSERS.get("kitesurf"))
    assert actual_endpoint == endpoint
    assert headers == {}
    assert binding["provider"] == "self-hosted"
    assert binding["native_network_fallback"] is True
    assert _request_bridge_options({}, "kitesurf", {"http://shop.test"}, binding)[
        "request_bridge_native_fallback"
    ] is True
    assert binding["deployment_id_sha256"] == hashlib.sha256(b"private-deployment").hexdigest()
    assert "account_id_sha256" not in binding
    assert binding["image"] == image
    assert binding["source_commit"] == revision
    assert binding["js_engine"] == "boa"
    assert binding["endpoint_sha256"] == hashlib.sha256(endpoint.encode()).hexdigest()
    assert endpoint not in json.dumps(binding)
    assert "private-deployment" not in json.dumps(binding)
    remote = {**binding, "runtime_metadata": _REMOTE_RUNTIME}
    identity, public = runtime_identity({"binary_sha256": None, "remote_browser": remote})
    assert public == {"remote_browser": remote}
    for change in ({"image": image.replace("a" * 64, "c" * 64)}, {"js_engine": "v8"}):
        changed, _ = runtime_identity({"remote_browser": {**remote, **change}})
        assert changed != identity


@pytest.mark.parametrize("change", [
    {"KITESURF_CDP_ENDPOINT": "http://browser.test"},
    {"KITESURF_CDP_ENDPOINT": "ws://user:private@browser.test/devtools/browser"},
    {"KITESURF_CDP_ENDPOINT": "ws://browser.test/devtools/browser?secret=private"},
    {"KITESURF_IMAGE": "ghcr.io/cloudflare/kitesurf:latest"},
    {"KITESURF_SOURCE_COMMIT": "main"},
    {"KITESURF_DEPLOYMENT_ID": ""},
    {"KITESURF_JS_ENGINE": ""},
    {"KITESURF_JS_ENGINE": "unknown"},
])
def test_pinned_kitesurf_deployment_rejects_ambiguous_or_unpinned_configuration(change):
    values = {
        "KITESURF_CDP_ENDPOINT": "ws://browser.test/devtools/browser",
        "KITESURF_IMAGE": "ghcr.io/cloudflare/kitesurf@sha256:" + "a" * 64,
        "KITESURF_SOURCE_COMMIT": "b" * 40,
        "KITESURF_DEPLOYMENT_ID": "deployment",
        "KITESURF_JS_ENGINE": "boa",
        **change,
    }
    with pytest.raises(ValueError):
        BROWSERS.get("kitesurf").hosted_cdp(values)


@pytest.mark.parametrize("scope", [
    {},
    {"account_id_sha256": "a" * 64, "deployment_id_sha256": "b" * 64},
    {"deployment_id_sha256": "not-a-digest"},
])
def test_remote_runtime_rejects_missing_ambiguous_or_invalid_identity_scope(scope):
    from harness.trajectory_replay.runtime_identity import runtime_identity

    remote = {
        "provider": "self-hosted",
        "browser": "kitesurf",
        "protocol": "cdp",
        "endpoint_contract": "fixture",
        "runtime_metadata": _REMOTE_RUNTIME,
        **scope,
    }
    with pytest.raises(ValueError, match="identity"):
        runtime_identity({"binary_sha256": None, "remote_browser": remote})


def test_unauthenticated_remote_failure_hides_the_deployment_endpoint(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from harness.trajectory_replay import playwright_tool, remote_execution

    endpoint = "ws://private-kitesurf.example.test:8787/devtools/browser"

    class Tool:
        def __init__(self, *_args, **_kwargs):
            pass

        def _get_service(self):
            raise RuntimeError(f"connection closed: {endpoint}")

        def close(self):
            pass

    monkeypatch.setattr(playwright_tool, "PlaywrightReplayTool", Tool)
    result = remote_execution.run_replay_task(
        task_id=0, row={"actions": []},
        benchmark=SimpleNamespace(get_task=lambda _: object()),
        endpoint=endpoint, output=tmp_path, run_id="private-deployment",
        origins=set(), sites={}, catalog=SimpleNamespace(records={}),
        backend="playwright", engine="kitesurf", cdp_headers={},
    )
    assert result["status"] == "fail"
    assert "connection closed" in result["error"]
    assert endpoint not in result["error"]
    assert endpoint not in (tmp_path / "task-0" / "result.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("legacy", [False, True])
def test_confirmed_recovery_resumes_only_its_verified_progress_and_runtime(tmp_path, legacy):
    progress = tmp_path / 'progress.jsonl'
    progress.write_text(json.dumps({
        'task_id': 1, 'status': 'fail', 'runtime_poisoned': True,
    }) + '\n', encoding='utf-8')
    catalog_runner._record_verified_recovery(tmp_path, progress, _REMOTE_RUNTIME)
    confirmation = tmp_path / 'runtime-confirmation.json'
    record = json.loads(confirmation.read_text(encoding='utf-8'))
    if legacy:
        (tmp_path / 'manual-runtime-recoveries.jsonl').write_text(
            json.dumps(record) + '\n', encoding='utf-8',
        )
        confirmation.unlink()
    assert catalog_runner._has_verified_recovery(tmp_path, progress, _REMOTE_RUNTIME)
    assert not catalog_runner._has_verified_recovery(
        tmp_path, progress, {**_REMOTE_RUNTIME, 'product': 'different'},
    )
    original = progress.read_bytes()
    progress.write_bytes(original + original)
    assert not catalog_runner._has_verified_recovery(tmp_path, progress, _REMOTE_RUNTIME)
    progress.write_bytes(original)
    target = tmp_path / ('manual-runtime-recoveries.jsonl' if legacy
                         else 'runtime-confirmation.json')
    target.write_text(json.dumps({**record, 'task_id': 2}), encoding='utf-8')
    assert not catalog_runner._has_verified_recovery(tmp_path, progress, _REMOTE_RUNTIME)
    target.write_text('{broken', encoding='utf-8')
    assert not catalog_runner._has_verified_recovery(tmp_path, progress, _REMOTE_RUNTIME)
    progress.write_text(json.dumps({'task_id': 1, 'status': 'pass'}), encoding='utf-8')
    target.write_text(json.dumps(record), encoding='utf-8')
    assert not catalog_runner._has_verified_recovery(tmp_path, progress, _REMOTE_RUNTIME)


@pytest.mark.parametrize('error_type', [PermissionError, FileExistsError, ValueError])
def test_real_worker_nonretryable_failure_never_restarts_hosted_service(tmp_path, error_type):
    def run_task():
        raise error_type('invalid local setup')

    with pytest.raises(error_type, match='invalid local setup'):
        _run_remote_with_setup_recovery(
            task_id=7, task_dir=tmp_path / 'task-7', row={'actions': []},
            task_timeout_ms=2000, runtime_metadata=_REMOTE_RUNTIME,
            remote_endpoint=_REMOTE_ENDPOINT, remote_headers={}, run_task=run_task,
            recover_runtime=lambda: pytest.fail('local failure restarted the hosted service'),
        )


def test_nonportable_worker_timeout_preserves_completed_action_output(tmp_path, monkeypatch):
    from harness.trajectory_replay import remote_execution
    from tests.baselines.test_trajectory_replay_execution import _remote_task

    actions = [{'action': 'get_text', 'selector': '#answer', 'timeout_ms': 100}] * 2
    actual_run = remote_execution.run_replay_task

    def two_actions(**kwargs):
        kwargs['row']['actions'] = actions
        return actual_run(**kwargs)

    calls = 0

    def execute(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            threading.Event().wait(30)
        return 'success', 'completed output'

    monkeypatch.setattr(remote_execution, 'run_replay_task', two_actions)
    monkeypatch.setattr(remote_execution, '_execute_replay_call', execute)
    task_dir = tmp_path / 'remote/task-7'
    result = _run_remote_with_setup_recovery(
        task_id=7, task_dir=task_dir, row={'task_id': 7, 'actions': actions},
        task_timeout_ms=2000, runtime_metadata=_REMOTE_RUNTIME,
        remote_endpoint=_REMOTE_ENDPOINT, remote_headers={},
        run_task=lambda: _remote_task(tmp_path, monkeypatch, 'pass'),
    )
    trace = json.loads((task_dir / 'trace.json').read_text(encoding='utf-8'))
    assert trace[0]['status'] == 'success'
    assert trace[0]['result'] == 'completed output'
    assert trace[1]['index'] == 2 and trace[1]['status'] == 'fail'
    assert result['completed_actions'] == 1


@pytest.mark.parametrize('worker_error', [None, 'worker died'])
def test_interrupted_action_does_not_inherit_whole_task_duration(tmp_path, worker_error):
    trace = [
        {'index': 1, 'action': 'get_text', 'status': 'success', 'duration_ms': 60000,
         'result': 'retained'},
        {'index': 2, 'action': 'get_text', 'status': 'running', 'duration_ms': None},
    ]
    (tmp_path / '.trace.partial.json').write_text(json.dumps(trace), encoding='utf-8')
    result = finalize_interrupted_task(
        tmp_path, {'task_id': 7, 'actions': [{}, {}]}, duration_ms=61000,
        task_timeout_ms=180000, interruption_error=worker_error,
    )
    saved = json.loads((tmp_path / 'trace.json').read_text(encoding='utf-8'))
    assert saved[0] == trace[0]
    assert saved[1]['duration_ms'] is None
    assert result['duration_ms'] == 61000


@pytest.mark.parametrize("flags,expected", [
    ([], (92000, 92000)),
    (["--task-timeout-ms", "71000"], (71000, 71000)),
    (["--action-timeout-ms", "12000"], (12000, 92000)),
])
def test_catalog_run_uses_shared_timeout_settings(monkeypatch, flags, expected):
    monkeypatch.setenv("WEBSTONE_REPLAY_ACTION_TIMEOUT_MS", "task")
    monkeypatch.setenv("WEBSTONE_REPLAY_TASK_TIMEOUT_MS", "92000")
    monkeypatch.setattr("sys.argv", ["catalog-run", "--site-map", "sites",
        "--environment-profile", "environment", "--site-reset-receipt", "reset",
        "--output", "unused", *flags])
    captured = []
    monkeypatch.setattr(catalog_runner, "_execute_catalog", captured.append)
    monkeypatch.setattr(catalog_runner, "_require_complete_catalog", lambda _: None)
    catalog_runner.main()
    assert (captured[0].action_timeout_ms, captured[0].task_timeout_ms) == expected
