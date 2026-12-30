"""Controls for the diagnostic original-failure cohort runner."""

from __future__ import annotations

import http.server
import json
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from webarena_verified.types.task import WebArenaSite

from harness.environments.webarena.topology import RECORDING_GATEWAYS
from harness.record_io import canonical_json_sha256
from harness.trajectory_replay import remote_execution
from harness.trajectory_replay.catalog_runner import _host_resolver_rules
from harness.trajectory_replay.remote_execution import (
    _browser_command,
    _browser_env,
    _read_retrieval_contract,
    _task_type,
    _verify_result_evidence,
    _wait_cdp,
)
from harness.trajectory_replay.remote_runtime import rebind_remote_calls

GW = RECORDING_GATEWAYS[0]


def _sites() -> dict[WebArenaSite, str]:
    return {
        WebArenaSite.SHOPPING: "https://shopping.example.test",
        WebArenaSite.SHOPPING_ADMIN: "https://admin.example.test/admin",
        WebArenaSite.REDDIT: "https://reddit.example.test",
        WebArenaSite.GITLAB: "https://gitlab.example.test",
    }


def _retrieval_contract(task_id, calls):
    return {
        "schema": "lex_replay_current_run_retrieval/1",
        "task_id": task_id,
        "canonical_calls_sha256": canonical_json_sha256(calls),
        "sources": [
            {
                "name": "observed",
                "step": len(calls),
                "action_sha256": canonical_json_sha256(calls[-1]),
                "decode": "json",
            }
        ],
        "projection": {"source": "observed", "pointer": "/value"},
    }



def test_retrieval_contract_is_bound_to_executed_remote_calls() -> None:
    task_id = 108
    root = Path("evaluation/trajectory-replay/webarena-verified/retrieval-candidates")
    sites = _sites()

    def rebound_sha256(candidate):
        rebound = rebind_remote_calls(
            candidate["tool_calls"], sites, {"127.0.0.1", GW, "host.docker.internal"}
        )
        return canonical_json_sha256(rebound)

    candidate = json.loads((root / f"task-{task_id}.json").read_text(encoding="utf-8"))
    row = {"bound_calls_sha256": rebound_sha256(candidate)}
    assert _read_retrieval_contract(task_id, row, sites) == candidate
    with pytest.raises(ValueError, match="differ from frozen bound calls"):
        _read_retrieval_contract(task_id, {"bound_calls_sha256": "0" * 64}, sites)

    # A catalog may freeze the contract inside the row; its identity must still match.
    embedded = {
        "source_actions": candidate["tool_calls"],
        "retrieval_contract": candidate["retrieval_contract"],
        "bound_calls_sha256": row["bound_calls_sha256"],
    }
    assert _read_retrieval_contract(task_id, embedded, sites) == candidate
    embedded["retrieval_contract"] = {**embedded["retrieval_contract"], "task_id": 109}
    with pytest.raises(ValueError, match="identity mismatch"):
        _read_retrieval_contract(task_id, embedded, sites)

    # A qualified source revision replaces the default candidate path.
    revision = root / "task-108-ajax-proposal.json"
    revised = json.loads(revision.read_text(encoding="utf-8"))
    row = {
        "bound_calls_sha256": rebound_sha256(revised),
        "source_revision": {"path": str(revision)},
    }
    assert _read_retrieval_contract(task_id, row, sites) == revised


def test_embedded_retrieval_contract_validates_effective_calls_after_action_override() -> None:
    task_id = 28
    sites = _sites()
    source_action = {
        "action": "evaluate",
        "script": "const value = 1; return value;",
    }
    observation = {"action": "evaluate", "script": 'return {"value": 1};'}
    source_calls = [source_action, observation]
    contract = _retrieval_contract(task_id, source_calls)
    amendment = {
        "task_id": task_id,
        "action_index": 1,
        "precondition_action_sha256": canonical_json_sha256(source_action),
        "set": {"script_mode": "function_body"},
    }
    effective_calls = [{**source_action, "script_mode": "function_body"}, observation]
    overrides_sha256 = "a" * 64
    row = {
        "source_actions": source_calls,
        "retrieval_contract": contract,
        "bound_calls_sha256": canonical_json_sha256(effective_calls),
        "action_overrides": {
            "schema": "lex_webarena_replay_action_overrides/1",
            "source_sha256": overrides_sha256,
            "amendments_sha256": canonical_json_sha256([amendment]),
            "amendments": [amendment],
        },
    }

    candidate = _read_retrieval_contract(task_id, row, sites)

    assert candidate["tool_calls"] == source_calls
    assert candidate["retrieval_contract"]["canonical_calls_sha256"] == canonical_json_sha256(
        source_calls
    )


def test_embedded_retrieval_contract_rejects_stale_override_precondition() -> None:
    task_id = 28
    action = {"action": "evaluate", "script": "return true;"}
    amendment = {
        "task_id": task_id,
        "action_index": 1,
        "precondition_action_sha256": "0" * 64,
        "set": {"script_mode": "function_body"},
    }
    row = {
        "source_actions": [action],
        "retrieval_contract": {"task_id": task_id},
        "bound_calls_sha256": "0" * 64,
        "action_overrides": {
            "schema": "lex_webarena_replay_action_overrides/1",
            "source_sha256": "a" * 64,
            "amendments_sha256": canonical_json_sha256([amendment]),
            "amendments": [amendment],
        },
    }

    with pytest.raises(ValueError, match="precondition changed"):
        _read_retrieval_contract(task_id, row, _sites())


def test_embedded_retrieval_contract_rebinds_its_recorded_deployment() -> None:
    task_id = 243
    sites = _sites()
    source_sites = {WebArenaSite.GITLAB: "https://old-gitlab.example.test"}
    calls = [{"action": "navigate", "url": "https://old-gitlab.example.test/owner/project"}]
    calls.append({"action": "evaluate", "script": 'return {"value": 1};'})
    contract = _retrieval_contract(task_id, calls)
    rebound = rebind_remote_calls(calls, sites, set(), source_sites)
    row = {
        "source_actions": calls,
        "source_site_urls": {site.value: url for site, url in source_sites.items()},
        "retrieval_contract": contract,
        "bound_calls_sha256": canonical_json_sha256(rebound),
    }
    assert rebound[0]["url"] == "https://gitlab.example.test/owner/project"
    assert _read_retrieval_contract(task_id, row, sites)["tool_calls"] == calls
    row["source_site_urls"] = {"gitlab": "https://different-gitlab.example.test"}
    with pytest.raises(ValueError, match="differ from frozen bound calls"):
        _read_retrieval_contract(task_id, row, sites)


def test_response_type_comes_from_task_contract() -> None:
    expected = SimpleNamespace(model_dump=lambda **kwargs: {"task_type": "MUTATE"})
    task = SimpleNamespace(
        task_id=1,
        eval=[SimpleNamespace(evaluator="AgentResponseEvaluator", expected=expected)],
    )
    assert _task_type(task) == "MUTATE"
    task.eval[0].expected = SimpleNamespace(model_dump=lambda **kwargs: {"task_type": "RETRIEVE"})
    with pytest.raises(ValueError, match="response type unavailable"):
        _task_type(task)


def test_chromium_qualification_uses_a_separate_ephemeral_profile() -> None:
    chrome = _browser_command(
        SimpleNamespace(engine="chromium", binary=Path("/opt/chrome")),
        9222,
        "/tmp/qualification-profile",
    )
    moli = _browser_command(
        SimpleNamespace(engine="moli", binary=Path("/opt/moli")),
        9222,
        "/tmp/qualification-profile",
    )
    assert chrome[0] == "/opt/chrome"
    assert "--headless=new" in chrome
    expected_disabled = "HttpsUpgrades,HttpsFirstBalancedMode,HttpsFirstModeIncognito"
    assert f"--disable-features={expected_disabled}" in chrome
    assert not any("disable-web-security" in arg for arg in chrome)
    assert "--user-data-dir=/tmp/qualification-profile" in chrome
    assert moli[0:2] == ["/opt/moli", "serve"]
    assert moli[-2:] == ["--profile-dir", "/tmp/qualification-profile"]


def test_moli_transfer_limit_is_optional_and_accepts_zero(monkeypatch):
    args = SimpleNamespace(engine="moli", binary=Path("/opt/moli"))
    monkeypatch.delenv("WEBSTONE_MOLI_HTTP_TIMEOUT_MS", raising=False)
    assert "--http-timeout" not in _browser_command(args, 9222, "/tmp/profile")
    for value in ("0", "90000"):
        monkeypatch.setenv("WEBSTONE_MOLI_HTTP_TIMEOUT_MS", value)
        command = _browser_command(args, 9222, "/tmp/profile")
        assert command[command.index("--http-timeout") + 1] == value
    monkeypatch.setenv("WEBSTONE_MOLI_HTTP_TIMEOUT_MS", "-1")
    with pytest.raises(ValueError):
        _browser_command(args, 9222, "/tmp/profile")


def test_comparison_browsers_use_their_native_cdp_serve_contracts() -> None:
    lightpanda = _browser_command(
        SimpleNamespace(engine="lightpanda", binary=Path("/opt/lightpanda")),
        9222,
        "/tmp/qualification-profile",
    )
    obscura = _browser_command(
        SimpleNamespace(engine="obscura", binary=Path("/opt/obscura")),
        9222,
        "/tmp/qualification-profile",
    )
    assert lightpanda == [
        "/opt/lightpanda",
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        "9222",
        "--load-resources",
        "stylesheet",
        "--load-resources",
        "iframe",
        "--load-resources",
        "image",
        "--load-resources",
        "worker",
        "--load-resources",
        "beacon",
    ]
    assert obscura == [
        "/opt/obscura",
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        "9222",
        "--storage-dir",
        "/tmp/qualification-profile",
        "--allow-private-network",
    ]


def test_chromium_binds_profile_declared_private_ingress() -> None:
    profile = {"host_overrides": [{"pattern": "*.dev.example.test", "address": "192.0.2.142"}]}
    rules = _host_resolver_rules(profile, "chromium")
    chrome = _browser_command(
        SimpleNamespace(engine="chromium", binary=Path("/opt/chrome"), host_resolver_rules=rules),
        9222,
        "/tmp/qualification-profile",
    )
    assert "--host-resolver-rules=MAP *.dev.example.test 192.0.2.142" in chrome
    assert _host_resolver_rules(profile, "moli") is None
    legacy = {"browser_host_resolver_rules": "MAP legacy.example 127.0.0.1"}
    assert _host_resolver_rules(legacy, "chromium") == "MAP legacy.example 127.0.0.1"


def test_diting_browser_adapter_launch_contract_and_host_map(
    tmp_path: Path, monkeypatch
) -> None:
    from harness.environments.browser import (
        BROWSERS,
        CONTEXT_REQUEST_COOKIE_SHARING,
        HOST_RESOLVER_RULES,
        MULTIPLE_PAGES,
        NETWORK_RESET_CDP,
        STORAGE_CDP,
    )

    monkeypatch.setenv("DITING_TOKEN", "ambient-secret")
    monkeypatch.setenv("DITING_INIT_SCRIPT", "/tmp/ambient.js")
    monkeypatch.setenv("DITING_HOST_MAP", "stale.test=127.0.0.1")

    adapter = BROWSERS.get("diting")
    assert adapter.label == "Diting"
    assert adapter.has(
        MULTIPLE_PAGES,
        NETWORK_RESET_CDP,
        CONTEXT_REQUEST_COOKIE_SHARING,
        HOST_RESOLVER_RULES,
    )
    assert not adapter.has(STORAGE_CDP)

    profile_dir = str(tmp_path / "qualification-profile")
    plain_args = SimpleNamespace(engine="diting", binary=Path("/opt/diting"))
    assert _browser_command(plain_args, 9222, profile_dir) == [
        "/opt/diting",
        "--allow-private-network",
    ]
    plain_env = _browser_env(plain_args, 9222, profile_dir)
    assert plain_env is not None
    assert plain_env["DITING_BIND"] == "127.0.0.1:9222"
    assert plain_env["DITING_EPHEMERAL"] == "1"
    assert plain_env["DITING_NO_PLUGINS"] == "1"
    assert plain_env["DITING_RESTORE_SESSIONS"] == "0"
    assert plain_env["DITING_STORE_PATH"] == str(tmp_path / "qualification-profile" / "cache.db")
    assert plain_env["DITING_COOKIE_STORE_DIR"] == profile_dir
    assert plain_env["DITING_STORAGE_DIR"] == str(tmp_path / "qualification-profile" / "storage")
    assert "DITING_TOKEN" not in plain_env
    assert "DITING_INIT_SCRIPT" not in plain_env
    assert "DITING_HOST_MAP" not in plain_env

    profile = {"host_overrides": [{"pattern": "*.dev.example.test", "address": "192.0.2.142"}]}
    rules = _host_resolver_rules(profile, "diting")
    assert rules == "MAP *.dev.example.test 192.0.2.142"
    routed_args = SimpleNamespace(
        engine="diting",
        binary=Path("/opt/diting"),
        host_resolver_rules=f"EXCLUDE bypass.test, {rules}",
    )
    routed_env = _browser_env(routed_args, 0, profile_dir)
    assert routed_env is not None
    assert routed_env["DITING_BIND"] == "127.0.0.1:0"
    assert routed_env["DITING_HOST_MAP"] == "!bypass.test,*.dev.example.test=192.0.2.142"
    assert routed_env["DITING_PROXY"] == "none"

    for bad_rules in ("MAP a.test 127.0.0.1\nMAP b.test 127.0.0.1", "MAP a.test not-an-ip", "BAD"):
        bad_args = SimpleNamespace(
            engine="diting", binary=Path("/opt/diting"), host_resolver_rules=bad_rules
        )
        with pytest.raises(ValueError):
            _browser_command(bad_args, 0, profile_dir)
        with pytest.raises(ValueError):
            _browser_env(bad_args, 0, profile_dir)

    with pytest.raises(ValueError):
        _browser_env(plain_args, 70000, profile_dir)


def test_clearcote_browser_adapter_launch_contract() -> None:
    from harness.environments.browser import (
        BROWSERS,
        CONTEXT_REQUEST_COOKIE_SHARING,
        FULL_CDP,
        HOST_RESOLVER_RULES,
        REFERENCE,
        container_engines,
        default_engines,
    )

    adapter = BROWSERS.get("clearcote")
    assert adapter.label == "Clearcote"
    assert adapter.binary_env == "CLEARCOTE_BINARY"
    assert adapter.has(*FULL_CDP, CONTEXT_REQUEST_COOKIE_SHARING, HOST_RESOLVER_RULES)
    assert not adapter.has(REFERENCE)
    # Opt-in: it has an image but must not join a run that names no engines.
    assert adapter.configured_image() == "lex-webstone-clearcote:local"
    assert "clearcote" in container_engines()
    assert "clearcote" not in default_engines()
    assert default_engines() == ("chromium", "moli")

    args = SimpleNamespace(engine="clearcote", binary=Path("/opt/clearcote/chrome"))
    command = _browser_command(args, 9222, "/tmp/profile")
    assert command == [
        "/opt/clearcote/chrome",
        "--headless=new",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=HttpsUpgrades,HttpsFirstBalancedMode,HttpsFirstModeIncognito",
        "--fingerprint=7423",
        "--fingerprint-platform=linux",
        "--user-data-dir=/tmp/profile",
        "--remote-debugging-port=9222",
        "--remote-debugging-address=127.0.0.1",
        "about:blank",
    ]
    assert _browser_env(args, 9222, "/tmp/profile") is None

    args.host_resolver_rules = "MAP shop.example.test 127.0.0.1"
    routed = _browser_command(args, 0, "/tmp/profile")
    assert routed[-2:] == ["--host-resolver-rules=MAP shop.example.test 127.0.0.1", "about:blank"]

    args.host_resolver_rules = "MAP a.test 127.0.0.1\nMAP b.test 127.0.0.1"
    with pytest.raises(ValueError, match="one line"):
        _browser_command(args, 0, "/tmp/profile")


def test_clearcote_container_uses_the_adapter_seed_persona_and_pinned_version() -> None:
    from harness.environments.browser.clearcote import FINGERPRINT_SEED
    from harness.trajectory_replay.public_webarena.runner import (
        IMAGE_RECIPES,
        pinned_image_version,
    )

    recipes = Path(__file__).resolve().parents[2] / IMAGE_RECIPES
    switches = (recipes / "start-clearcote.sh").read_text(encoding="utf-8").split()
    assert f"--fingerprint={FINGERPRINT_SEED}" in switches
    assert "--fingerprint-platform=linux" in switches
    assert pinned_image_version("clearcote") == "158.0.8127.107"


def test_start_local_browser_passes_adapter_environment(tmp_path: Path, monkeypatch) -> None:
    binary = tmp_path / "diting-stub"
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o700)
    captured: dict[str, object] = {}

    class StubProcess:
        pid = 424242

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

    def fake_popen(command, **kwargs):
        captured["command"] = command
        captured["env"] = kwargs.get("env")
        return StubProcess()

    monkeypatch.setattr(remote_execution.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(remote_execution, "_kernel_assigned_port", lambda _proc: 19222)
    monkeypatch.setattr(remote_execution, "_wait_cdp", lambda _ep, _proc: None)

    profile_dir = str(tmp_path / "profile")
    proc, endpoint = remote_execution.start_local_browser(
        SimpleNamespace(
            engine="diting",
            binary=binary,
            host_resolver_rules="MAP shop.example.test 127.0.0.1",
        ),
        profile_dir,
    )
    assert endpoint == "http://127.0.0.1:19222"
    assert proc.pid == 424242
    assert captured["command"] == [str(binary), "--allow-private-network"]
    env = captured["env"]
    assert isinstance(env, dict)
    assert env["DITING_BIND"] == "127.0.0.1:0"
    assert env["DITING_NO_PLUGINS"] == "1"
    assert env["DITING_HOST_MAP"] == "shop.example.test=127.0.0.1"


def test_formal_evidence_boundary_rejects_missing_or_changed_files(tmp_path: Path) -> None:
    import hashlib

    directory = tmp_path / "task-29"
    directory.mkdir()
    trace = directory / "trace.json"
    trace.write_text("[]\n", encoding="utf-8")
    digest = hashlib.sha256(trace.read_bytes()).hexdigest()
    rows = [{"task_id": 29, "evidence_sha256": {"trace": digest}}]
    _verify_result_evidence(tmp_path, rows)
    trace.write_text("[{}]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="evidence hash changed"):
        _verify_result_evidence(tmp_path, rows)
    trace.unlink()
    trace.symlink_to(tmp_path / "missing.json")
    with pytest.raises(ValueError, match="evidence hash changed"):
        _verify_result_evidence(tmp_path, rows)


def test_wait_cdp_pauses_between_non_ready_responses(monkeypatch) -> None:
    class Response:
        status = 204

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    sleeps: list[float] = []
    monkeypatch.setattr(
        "harness.trajectory_replay.remote_execution.urllib.request.urlopen",
        lambda *_args, **_kwargs: Response(),
    )
    monkeypatch.setattr(
        "harness.trajectory_replay.remote_execution.time.sleep", sleeps.append
    )

    with pytest.raises(TimeoutError, match="CDP did not become ready"):
        _wait_cdp("http://127.0.0.1:9", SimpleNamespace(poll=lambda: None))

    assert sleeps == [0.1] * 300


_NATIVE_SERVER = """\
#!{python}
import http.server, json, os, sys

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({{"owner": os.getpid()}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass

port = int(sys.argv[sys.argv.index("--port") + 1])
http.server.HTTPServer(("127.0.0.1", port), Handler).serve_forever()
"""


class _ForeignCdp(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"owner": "foreign"}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def test_local_browser_endpoint_cannot_be_taken_by_another_process(
    tmp_path: Path, monkeypatch
) -> None:
    """Another process that claims a requested port before the spawn must not win."""

    binary = tmp_path / "server"
    binary.write_text(_NATIVE_SERVER.format(python=sys.executable), encoding="utf-8")
    binary.chmod(0o700)
    foreign: list[http.server.HTTPServer] = []
    real_popen = subprocess.Popen

    def popen_after_a_lost_race(command, **kwargs):
        requested = int(command[command.index("--port") + 1])
        if requested:
            server = http.server.HTTPServer(("127.0.0.1", requested), _ForeignCdp)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            foreign.append(server)
        return real_popen(command, **kwargs)

    monkeypatch.setattr(remote_execution.subprocess, "Popen", popen_after_a_lost_race)
    process, endpoint = remote_execution.start_local_browser(
        SimpleNamespace(engine="lightpanda", binary=binary), str(tmp_path / "profile")
    )
    try:
        with urllib.request.urlopen(endpoint + "/json/version", timeout=5) as response:
            assert json.load(response) == {"owner": process.pid}
    finally:
        remote_execution.stop_browser(process)
        for server in foreign:
            server.shutdown()
            server.server_close()


def test_local_browser_that_exits_before_binding_is_reported(tmp_path: Path) -> None:
    binary = tmp_path / "server"
    binary.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    binary.chmod(0o700)

    with pytest.raises(RuntimeError, match="browser exited before CDP was ready: 3"):
        remote_execution.start_local_browser(
            SimpleNamespace(engine="lightpanda", binary=binary), str(tmp_path / "profile")
        )


def test_local_browser_is_stopped_when_startup_is_interrupted(
    tmp_path: Path, monkeypatch
) -> None:
    binary = tmp_path / "server"
    binary.write_text(_NATIVE_SERVER.format(python=sys.executable), encoding="utf-8")
    binary.chmod(0o700)
    started: list[subprocess.Popen] = []
    real_popen = subprocess.Popen

    def recording_popen(command, **kwargs):
        started.append(real_popen(command, **kwargs))
        return started[-1]

    def interrupted(*_args):
        raise KeyboardInterrupt

    monkeypatch.setattr(remote_execution.subprocess, "Popen", recording_popen)
    monkeypatch.setattr(remote_execution, "_wait_cdp", interrupted)

    with pytest.raises(KeyboardInterrupt):
        remote_execution.start_local_browser(
            SimpleNamespace(engine="lightpanda", binary=binary), str(tmp_path / "profile")
        )

    assert len(started) == 1
    try:
        assert started[0].poll() is not None
    finally:
        started[0].kill()
        started[0].wait()


def test_cohort_teardown_never_waits_without_a_bound(tmp_path: Path, monkeypatch) -> None:
    class UnkillableBrowser:
        def __init__(self) -> None:
            self.kills = 0

        def poll(self):
            return None

        def terminate(self) -> None:
            pass

        def kill(self) -> None:
            self.kills += 1

        def wait(self, timeout=None):
            assert timeout is not None, "unbounded wait for the browser"
            raise subprocess.TimeoutExpired("browser", timeout)

    def readiness_fails(*_args):
        raise RuntimeError("readiness failed")

    browser = UnkillableBrowser()
    for name, stub in {
        "cohort_reference_hashes": lambda _args: {},
        "preflight_cohort": lambda _args: ({"task_ids": [1], "tasks": [{}]}, {}, None, {1: {}}),
        "reset_cohort": lambda *_args: "reset",
        "load_corrections": lambda: None,
        "start_local_browser": lambda *_args: (browser, "http://127.0.0.1:1"),
        "verify_browser_session": readiness_fails,
    }.items():
        monkeypatch.setattr(remote_execution, name, stub)
    monkeypatch.setitem(
        sys.modules,
        "agent.tools.browser.browser_tool",
        SimpleNamespace(BrowserTool=lambda config: None),
    )

    with pytest.raises(subprocess.TimeoutExpired):
        remote_execution.run_cohort(
            SimpleNamespace(cowagent=tmp_path, output=tmp_path / "run", tasks=None)
        )

    assert browser.kills == 1


def _process_member(*, listening=(), error=None, children=()):
    def net_connections(kind):
        assert kind == "tcp"
        if error:
            raise error
        return [
            SimpleNamespace(
                status=psutil.CONN_LISTEN, laddr=SimpleNamespace(ip="127.0.0.1", port=port)
            )
            for port in listening
        ]

    return SimpleNamespace(
        net_connections=net_connections, children=lambda recursive: list(children)
    )


@pytest.mark.parametrize(
    "error", [psutil.NoSuchProcess(2), psutil.AccessDenied(2)]
)
def test_uninspectable_child_does_not_hide_the_browser_listener(monkeypatch, error) -> None:
    owner = _process_member(listening=[9222], children=[_process_member(error=error)])
    monkeypatch.setattr(remote_execution.psutil, "Process", lambda _pid: owner)

    port = remote_execution._kernel_assigned_port(SimpleNamespace(pid=1, poll=lambda: None))

    assert port == 9222


def test_exiting_browser_that_denies_inspection_is_reported_as_exited(monkeypatch) -> None:
    owner = _process_member(error=psutil.AccessDenied(1))
    polls = iter([None, 3])
    monkeypatch.setattr(remote_execution.psutil, "Process", lambda _pid: owner)
    monkeypatch.setattr(remote_execution.time, "sleep", lambda _seconds: None)

    with pytest.raises(RuntimeError, match="browser exited before CDP was ready: 3"):
        remote_execution._kernel_assigned_port(
            SimpleNamespace(pid=1, returncode=3, poll=lambda: next(polls))
        )


def test_cohort_reference_hashes_cover_the_shared_replay_loop_and_evaluators(monkeypatch):
    seen = {}
    monkeypatch.setattr(remote_execution, "checked_file_sha256",
                        lambda path, name: seen.setdefault(name, Path(path)) and "hash")
    monkeypatch.setattr(remote_execution, "load_corrections",
                        lambda: SimpleNamespace(records={}))
    args = SimpleNamespace(manifest=Path("m"), binary=Path("b"), site_map=Path("s"),
                           cohort_reset_hook=Path("h"), cowagent=Path("c"),
                           selection=Path("sel"), dataset=Path("d"))
    remote_execution.cohort_reference_hashes(args)
    package = Path(remote_execution.__file__).resolve().parent
    assert seen["replay_loop"] == package / "core" / "runner.py"
    assert seen["evaluator_registry"] == package / "core" / "evaluators.py"
    assert seen["catalog_evaluators"] == package / "catalog_evaluators.py"
