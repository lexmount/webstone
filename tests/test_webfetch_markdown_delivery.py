import pytest

from lexbench_webfetch.response_input import check_document


@pytest.mark.parametrize(
    "body", ["", "  ", "<html>hi</html>", "<!doctype html>", "%PDF-1.7", "PK\x03\x04"]
)
def test_reject_wrong_document_type(body):
    with pytest.raises(ValueError):
        check_document(body, "markdown")


def request(config, *, timeout=45, runs=1):
    from harness.web_fetch.markdown_delivery import validate_requests
    from harness.web_fetch.providers import build_provider
    from lexbench_webfetch.models import EvalCase

    case = EvalCase("opaque", "public", "https://example.com/a", "dynamic", [], track="dynamic")
    validate_requests(build_provider("candidate", config), [case], timeout, runs)


@pytest.mark.parametrize(
    "config",
    [
        dict(type="headless_markdown", engine="chromium"),
        dict(type="headless_markdown", engine="kitesurf"),
        dict(type="headless_html", engine="obscura"),
        dict(type="headless_markdown", engine="lightpanda", case_options={"one": {}}),
        dict(
            type="headless_markdown",
            engine="lightpanda",
            native_metadata={"script_source": "document.body"},
        ),
        dict(type="headless_markdown", engine="lightpanda", dataset="my-input"),
        dict(
            type="diting",
            uniform_native_parameters=True,
            category_options={"dynamic": {"format": "html"}},
        ),
        dict(
            type="diting",
            uniform_native_parameters=True,
            category_options={"dynamic": {"timeout_ms": 42000}},
        ),
        dict(type="diting", uniform_native_parameters=True, category_options={"example.com": {}}),
        dict(
            type="moli_webfetch",
            uniform_native_parameters=True,
            native_arguments_by_category={
                "dynamic": ["fetch", "--dump", "html", "--timeout-ms", "45000"]
            },
        ),
    ],
)
def test_refuse_unsupported_and_assisted_routes_before_navigation(config):
    with pytest.raises(ValueError):
        request(config)


def test_shared_deadline_and_one_run():
    config = dict(type="headless_markdown", engine="obscura")
    request(config)
    for wrong in [1, 44, 46, 90]:
        with pytest.raises(ValueError):
            request(config, timeout=wrong)
    with pytest.raises(ValueError):
        request(config, runs=2)


def test_answer_has_one_source_and_permits_inline_markup():
    from harness.web_fetch.markdown_delivery import verify_delivery
    from harness.web_fetch.models import ProviderResult

    result = ProviderResult(
        True, "# A\r\n  <em>inline</em>", metadata={"answer_format": "markdown"}
    )
    verify_delivery(result)
    assert result.content == "# A\r\n  <em>inline</em>"
    result.metadata["links"] = [{"title": "extra", "href": "https://example.com/detail"}]
    with pytest.raises(ValueError):
        verify_delivery(result)


def test_dataset_and_provider_settings_are_independent():
    import json

    from harness.web_fetch.method_profiles import PROFILE_PATH

    for entry in json.loads(PROFILE_PATH.read_bytes())["profiles"]:
        assert not any("dataset" in key or "timeout_seconds" == key for key in entry)
        for key, args in entry["provider_defaults"].get("native_arguments_by_category", {}).items():
            if key != "media_file":
                assert args[args.index("--dump") + 1] == "markdown"
        for key, opts in entry["provider_defaults"].get("category_options", {}).items():
            if key != "media_file":
                assert opts["format"] == "markdown"


def test_only_answer_supplies_scored_content():

    from lexbench_webfetch.scoring import score_attempt

    case = dict(
        url="https://example.org",
        track="web",
        task_kind="body",
        expected_any=["Only in metadata"],
        min_content_chars=1,
    )
    artifact = b"# A delivered heading"
    meta = dict(
        delivery_contract="native-markdown/1",
        answer_format="markdown",
    )
    baseline = score_attempt(case, artifact, ok=True, metadata=meta)
    supplied = score_attempt(
        case,
        artifact,
        ok=True,
        title="Only in metadata",
        metadata={**meta, "page_information": {"title": "Only in metadata"}},
    )
    assert baseline == supplied


@pytest.mark.parametrize("engine", ["diting", "moli-webfetch", "lightpanda", "obscura"])
def test_cli_is_independent_of_target_and_expected_answer(engine):
    from types import SimpleNamespace

    from harness.web_fetch.providers import build_provider

    provider = build_provider("local", {"type": "markdown_cli", "engine": engine})
    for group in ("web", "dynamic", "articles", "challenge", "risk_control", "image", "document"):
        commands = []
        for key in ("alpha", "beta"):
            case = SimpleNamespace(
                id=key,
                url=f"https://{key}.example.org/{key}",
                track=group,
                task_kind="body",
                target_language="en",
                expected_any=[key],
            )
            cmd = provider.command(case)
            assert cmd.count(case.url) == 1
            cmd.remove(case.url)
            assert "markdown" in cmd
            assert not {"--selector", "--eval", "--wait-script", "--raw", "html"} & set(cmd)
            assert not any(key in arg for arg in cmd)
            commands.append(cmd)
        assert commands[0] == commands[1]


def test_only_two_local_engines_share_the_converter():
    import time

    from harness.web_fetch.providers import build_provider

    def local(engine):
        return build_provider(engine, {"type": "markdown_cli", "engine": engine})

    with pytest.raises(ValueError):
        local("kitesurf")
    assert local("chromium").converter == local("kitesurf-local").converter
    for engine in ("diting", "obscura", "lightpanda", "moli-webfetch"):
        assert local(engine).converter is None
    page = b'<html><body><h1>Title</h1><a href="https://example.com/">More</a></body></html>'
    convert_html = local("chromium").convert_html
    assert convert_html(page, 0, time.monotonic() + 5).startswith(b"# Title")
    assert b"[More]" in convert_html(page, 1, time.monotonic() + 5)


def test_cli_rejects_arbitrary_flags_and_unverified_binaries():
    import sys

    from harness.web_fetch.providers import build_provider

    config = dict(type="markdown_cli", engine="diting", binary=sys.executable)
    assert build_provider("local", config).validate()
    with pytest.raises(ValueError, match="pinned"):
        build_provider("local", {**config, "arguments": ["--selector", "main"]})


@pytest.mark.parametrize("engine", ["diting", "moli-webfetch", "lightpanda", "obscura"])
def test_reports_distinguish_cli_from_other_interfaces(engine):
    from harness.web_fetch.providers import build_provider
    from harness.web_fetch.report_interfaces import browser_task_interface_matrix
    from harness.web_fetch.report_model import RenderContext

    p = build_provider("local", {"type": "markdown_cli", "engine": engine})
    args = p.method["arguments"]["dynamic"]
    meta = dict(engine=engine, interface="cli", output="markdown", source="stdout", arguments=args)
    records = [
        dict(provider="local", case_id="x", provider_type="markdown_cli", provider_metadata=meta)
    ]
    for compact in (False, True):
        report = browser_task_interface_matrix(
            {"x": {"track": "dynamic"}}, ["local"], records, compact=compact, ctx=RenderContext()
        )
        cell = report["rows"][0]["cells"]["local"][0]
        assert cell["mode"] == "markdown"
        assert "CLI" in cell["description"]
        assert " ".join(args) in cell["description"]


def test_preview_checks_frozen_answers_instead_of_guessing_missing_reference(tmp_path, monkeypatch):
    import json

    from harness.benchmarks import data
    from harness.web_fetch import config
    from harness.web_fetch.report_build import _verify_frozen_preview

    files = {
        "definitions/evaluation/test/" + n: {"sha256": "original"}
        for n in ("dataset.json", "source-inputs.json")
    }
    monkeypatch.setattr(data, "binding", lambda _: {"files": files})
    monkeypatch.setattr(data, "definition_path", lambda _, name: tmp_path / name.split("/")[-1])
    (tmp_path / "manifest.json").write_text(
        json.dumps({"dataset_sha256": "original"}), encoding="utf-8"
    )
    (tmp_path / "source-inputs.json").write_text(
        json.dumps({"kind": "frozen_reference_inputs", "trees": {}}), encoding="utf-8"
    )
    case = {"id": "task", "expected_any": ["one"]}
    monkeypatch.setattr(config, "load_dataset", lambda *a, **kw: ({"cases": [case]}, []))
    assert _verify_frozen_preview(tmp_path, {"cases": [case]})
    with pytest.raises(ValueError, match="locked definition"):
        _verify_frozen_preview(tmp_path, {"cases": [{**case, "expected_any": ["two"]}]})


def test_markdown_with_leading_comments():
    from lexbench_webfetch.response_input import InvalidDocument, check_document

    prefix = "<!-- note -->\n" * 10000
    check_document(prefix + "# Heading", "markdown")
    with pytest.raises(InvalidDocument):
        check_document(prefix + "<html>", "markdown")


def test_cancel_between_browser_and_conversion():
    import subprocess
    import time

    from harness.web_fetch.providers import build_provider

    provider = build_provider("local", dict(type="markdown_cli", engine="kitesurf-local"))
    assert not provider.validate()
    assert "version" not in provider._implementation_identity
    assert provider._implementation_identity["identity_status"] == "unverified"
    provider.cancel()
    with pytest.raises(subprocess.TimeoutExpired):
        provider.convert_html(b"<p>hello</p>", 0, time.monotonic() + 5)
    provider.begin_call()
    assert b"hello" in provider.convert_html(b"<p>hello</p>", 0, time.monotonic() + 5)


def test_local_cdp_waits_for_requested_loader_and_disposes_context(tmp_path):
    import subprocess
    from pathlib import Path

    from harness.web_fetch.providers import markdown_cli

    fake = tmp_path / "browser.cjs"
    fake.write_text(
        """
let loaded = false;
global.WebSocket = class {
    constructor() { setImmediate(() => this.onopen()); }
    send(request) {
        const {id, method, params} = JSON.parse(request);
        const reply = message => this.onmessage({data: JSON.stringify(message)});
        const load = loaderId => reply({
            method: "Page.lifecycleEvent", params: {name:"load", loaderId}});
        if (method === "Target.createBrowserContext" && !params.disposeOnDetach) process.exit(3);
        if (method === "Target.createTarget" && params.browserContextId !== "new") process.exit(4);
        if (method === "Page.navigate") {
            load("previous");
            setTimeout(() => { loaded = true; load("current"); }, 30);
        }
        if (method === "Target.disposeBrowserContext")
            process.stderr.write(params.browserContextId);
        reply({id, result: {browserContextId:"new", targetId:"target", sessionId:"session",
            loaderId:"current", result:{value:loaded ? "<html>complete</html>" : "partial"}}});
    }
    close() {}
};
""",
        encoding="utf-8",
    )
    helper = Path(markdown_cli.__file__).with_name("kitesurf_html.cjs")
    result = subprocess.run(
        ["node", "--require", str(fake), str(helper), "https://example.org"],
        capture_output=True,
        check=True,
        timeout=5,
    )
    assert result.stdout == b"<html>complete</html>"
    assert result.stderr == b"new"


def test_timeout_stops_child_holding_pipe_after_launcher_exits(tmp_path):
    import subprocess
    import sys
    import time

    from harness.web_fetch.providers import build_provider

    marker = tmp_path / "late"
    child = (
        "import pathlib,time; print('ready', flush=True); time.sleep(1.3); "
        f"pathlib.Path({str(marker)!r}).touch()"
    )
    launcher = f"import subprocess,sys; subprocess.Popen([sys.executable,'-c',{child!r}])"
    provider = build_provider("local", dict(type="markdown_cli", engine="chromium"))
    with pytest.raises(subprocess.TimeoutExpired):
        provider._run([sys.executable, "-c", launcher], time.monotonic() + 0.6)
    time.sleep(1.1)
    assert not marker.exists()


@pytest.mark.parametrize("exit_code", [0, 2])
def test_launcher_exit_stops_detached_browser_before_next_case(tmp_path, exit_code):
    import sys
    import time

    from harness.web_fetch.providers import build_provider

    marker = tmp_path / "unexpected-write"
    child = f"import time,pathlib; time.sleep(0.6); pathlib.Path({str(marker)!r}).touch()"
    launcher = (
        "import subprocess,sys; "
        f"subprocess.Popen([sys.executable,'-c',{child!r}], start_new_session=True,"
        "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); "
        f"sys.exit({exit_code})"
    )
    provider = build_provider("local", dict(type="markdown_cli", engine="chromium"))
    process, _, _ = provider._run([sys.executable, "-c", launcher], time.monotonic() + 5)
    assert process.returncode == exit_code
    time.sleep(0.9)
    assert not marker.exists()


def test_portable_cli_retries_once_and_preserves_last_latency(tmp_path):
    import json
    from dataclasses import asdict

    from harness.web_fetch.providers import build_provider
    from harness.web_fetch.runner import run_evaluation
    from lexbench_webfetch.models import EvalCase

    binary = tmp_path / "diting"
    provider = build_provider(
        "local", {"type": "markdown_cli", "engine": "diting", "binary": str(binary)}
    )
    binary.write_text("#!/bin/sh\necho 'diting 0.0.0'\n", encoding="utf-8")
    binary.chmod(0o755)
    assert provider.validate()
    version = provider.method["version"]
    binary.write_text(
        f"""#!/bin/sh
if [ "$1" = --version ]; then echo "diting {version}"; exit 0; fi
if [ ! -f "$0.called" ]; then
    touch "$0.called"
    echo "partial"
    echo "failed call" >&2
    exit 1
fi
echo "Expected"
""",
        encoding="utf-8",
    )
    case = EvalCase("one", "One", "https://example.com", "static", ["Expected"])
    output = tmp_path / "output"
    rows, _ = run_evaluation(
        output_dir=output,
        dataset_meta={"id": "single", "cases": [asdict(case)]},
        dataset_path=tmp_path / "missing.json",
        cases=[case],
        providers=[provider],
        provider_config_path=tmp_path / "providers.json",
        runs=1,
        timeout=45,
        delay=0,
    )
    assert len(rows) == 1 and rows[0]["metrics"]["content_pass"]
    row = json.loads((output / "results.jsonl").read_bytes())
    attempts = row["provider_metadata"]["retry"]["attempts"]
    assert len(attempts) == 2
    assert row["elapsed_ms"] == attempts[-1]["elapsed_ms"]
    assert (output / row["artifact_path"]).read_bytes() == b"Expected\n"
    assert any(p.read_bytes() == b"failed call\n" for p in output.rglob("*.log"))
    assert any(p.read_bytes() == b"partial\n" for p in output.rglob("*.bin"))


@pytest.mark.parametrize("confirmed", [True, False])
def test_cancel_and_worker_share_one_process_cleanup(monkeypatch, confirmed):
    import subprocess
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    from harness.web_fetch.providers import build_provider, markdown_cli

    communicating = threading.Event()
    cancelled = threading.Event()
    unwinding = threading.Event()
    cleanups = []

    class Process:
        def communicate(self, data, timeout):
            communicating.set()
            assert cancelled.wait(3)
            unwinding.set()
            raise subprocess.TimeoutExpired("browser", timeout)

        def wait(self, timeout):
            return 0

    def stop(process):
        cleanups.append(process)
        cancelled.set()
        assert unwinding.wait(3)
        return confirmed

    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: Process())
    monkeypatch.setattr(markdown_cli, "terminate_owned_process_tree", stop)
    provider = build_provider("local", dict(type="markdown_cli", engine="chromium"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(provider._run, ["browser"], time.monotonic() + 5)
        assert communicating.wait(3)
        provider.cancel()
        expected = subprocess.TimeoutExpired if confirmed else markdown_cli.ProcessCleanupError
        with pytest.raises(expected):
            worker.result(timeout=3)
    assert len(cleanups) == 1


def test_cli_reports_failed_inspection_without_private_details(monkeypatch):
    import subprocess
    import time

    from harness import process_ownership
    from harness.web_fetch.providers import build_provider, markdown_cli

    class Process:
        def communicate(self, data, timeout):
            return b"ok", b""

        def wait(self, timeout):
            return 0

    def denied(owner, *, deadline):
        raise PermissionError("private details")

    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: Process())
    monkeypatch.setattr(process_ownership, "process_snapshot", denied)
    provider = build_provider("local", dict(type="markdown_cli", engine="chromium"))
    with pytest.raises(markdown_cli.ProcessCleanupError, match="PermissionError") as exc:
        provider._run(["browser"], time.monotonic() + 5)
    assert "private details" not in str(exc.value)
