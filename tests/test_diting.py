"""Unit tests and frozen-HTML smoke tests for the Diting Web Fetch adapter."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from harness.platform_capabilities import sandbox_exec_available
from harness.web_fetch.benchmarks import BENCHMARKS
from harness.web_fetch.frozen_inputs import check_reported_version, fixture_server
from harness.web_fetch.providers import build_provider
from harness.web_fetch.providers.diting import DitingProvider
from harness.web_fetch.runner import run_frozen_cohort
from lexbench_webfetch.models import EvalCase

FROZEN_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Frozen Smoke Article</title></head>
<body>
  <header><nav><a href="/home">Site Nav</a></nav></header>
  <main>
    <article>
      <h1>Frozen Smoke Article</h1>
      <p>Main body paragraph with <code>inline_code()</code>.</p>
      <p id="js-slot">before-js</p>
      <table>
        <thead><tr><th>Metric</th><th>Value</th></tr></thead>
        <tbody><tr><td>Mode</td><td>Frozen</td></tr></tbody>
      </table>
    </article>
  </main>
  <footer>Copyright Notice</footer>
  <script>
    document.getElementById("js-slot").textContent = "inline-js-rendered";
  </script>
</body>
</html>
"""

FROZEN_RECORD = {
    "track_id": "diting-smoke-001",
    "url": "https://example.test/articles/frozen-smoke",
    "html": FROZEN_HTML,
    "groundtruth_content": "Frozen Smoke Article\n\nMain body paragraph",
    "meta": {"category": "smoke"},
}

FAKE_DITING_SCRIPT = """#!{python}
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request

args = sys.argv[1:]
if args == ["--version"]:
    delay = float(os.environ.get("FAKE_DITING_VERSION_SLEEP", "0"))
    if delay > 0:
        time.sleep(delay)
    print(os.environ.get("FAKE_DITING_VERSION", "diting 0.18.1"))
    sys.exit(0)

if not args or args[0] != "mcp":
    sys.stderr.write("unexpected args: " + repr(args) + "\\n")
    sys.exit(2)

mode = os.environ.get("FAKE_DITING_MODE", "fetch")
if mode == "sleep":
    time.sleep(5)
    sys.exit(0)
if mode == "crash":
    sys.stderr.write("fatal startup error\\n")
    sys.exit(3)

for raw_line in sys.stdin:
    line = raw_line.strip()
    if not line:
        continue
    msg = json.loads(line)
    req_id = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        reply = {{
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {{
                "protocolVersion": "2025-06-18",
                "capabilities": {{"tools": {{"listChanged": False}}}},
                "serverInfo": {{"name": "diting", "version": "0.18.1"}},
            }},
        }}
        print(json.dumps(reply), flush=True)
        continue
    if method == "tools/call":
        call_args = msg["params"]["arguments"]
        if mode == "rpc_error":
            print(json.dumps({{
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {{"code": -32602, "message": "invalid url"}},
            }}), flush=True)
            continue
        if mode == "tool_timeout":
            err_body = json.dumps({{"error": "navigation timed out", "error_kind": "timeout"}})
            print(json.dumps({{
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {{
                    "isError": True,
                    "content": [{{"type": "text", "text": f"HTTP 504: {{err_body}}"}}],
                }},
            }}), flush=True)
            continue
        if mode == "invalid_json":
            print(json.dumps({{
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {{
                    "isError": False,
                    "content": [{{"type": "text", "text": "not-json"}}],
                }},
            }}), flush=True)
            continue
        if mode == "oversized":
            sys.stdout.write("x" * 2048 + "\\n")
            sys.stdout.flush()
            continue
        if mode == "oversized_stderr_fast_exit":
            sys.stderr.write("e" * 2048 + "\\n")
            sys.stderr.flush()
            payload = {{
                "status": 200,
                "url": call_args["url"],
                "title": "Frozen Smoke Article",
                "content": "short ok body",
            }}
            print(json.dumps({{
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {{
                    "isError": False,
                    "content": [{{"type": "text", "text": json.dumps(payload)}}],
                }},
            }}), flush=True)
            sys.exit(0)

        record_path = os.environ.get("FAKE_DITING_RECORD")
        if record_path:
            with open(record_path, "w", encoding="utf-8") as handle:
                json.dump({{
                    "argv": args,
                    "call_args": call_args,
                    "env": {{
                        "DITING_DATA_DIR": os.environ.get("DITING_DATA_DIR"),
                        "DITING_NO_PLUGINS": os.environ.get("DITING_NO_PLUGINS"),
                        "DITING_STORE": os.environ.get("DITING_STORE"),
                        "DITING_EPHEMERAL": os.environ.get("DITING_EPHEMERAL"),
                        "DITING_DISABLE_CDP": os.environ.get("DITING_DISABLE_CDP"),
                        "DITING_PROXY": os.environ.get("DITING_PROXY"),
                        "DITING_PROXY_MODE": os.environ.get("DITING_PROXY_MODE"),
                        "SSL_CERT_FILE": os.environ.get("SSL_CERT_FILE"),
                        "HTTP_PROXY": os.environ.get("HTTP_PROXY"),
                    }},
                }}, handle)

        status = 200
        body = ""
        if mode == "http_404":
            status = 404
            body = "Not Found"
        else:
            cafile = os.environ.get("SSL_CERT_FILE")
            ssl_ctx = ssl.create_default_context(cafile=cafile) if cafile else None
            if ssl_ctx is not None and hasattr(ssl, "VERIFY_X509_STRICT"):
                ssl_ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
            handlers = [urllib.request.HTTPSHandler(context=ssl_ctx)]
            proxy = os.environ.get("DITING_PROXY")
            if proxy and call_args.get("use_proxy"):
                handlers.append(urllib.request.ProxyHandler({{"http": proxy, "https": proxy}}))
            else:
                handlers.append(urllib.request.ProxyHandler({{}}))
            opener = urllib.request.build_opener(*handlers)
            try:
                with opener.open(call_args["url"], timeout=5) as response:
                    status = response.status
                    body = response.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as err:
                status = err.code
                body = err.read().decode("utf-8", "replace")

        payload = {{
            "url": call_args["url"],
            "title": "Frozen Smoke Article",
            "content": "# Frozen Smoke Article\\n\\nFetched " + str(len(body)) + " bytes",
            "status": status,
            "tier": call_args.get("render_tier", "browser"),
            "truncated": False,
        }}
        print(json.dumps({{
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {{
                "isError": False,
                "content": [{{"type": "text", "text": json.dumps(payload)}}],
            }},
        }}), flush=True)
"""


@pytest.fixture
def fake_diting(tmp_path: Path) -> Path:
    binary = tmp_path / "fake-diting"
    binary.write_text(
        FAKE_DITING_SCRIPT.format(python=sys.executable),
        encoding="utf-8",
    )
    binary.chmod(0o700)
    return binary


def _case(url: str) -> EvalCase:
    return EvalCase(
        id="diting-smoke-001",
        name="Frozen Smoke Article",
        url=url,
        category="smoke",
        expected_any=["Frozen Smoke Article"],
    )


def test_validate_and_implementation_identity(fake_diting: Path):
    provider = build_provider(
        "diting",
        {
            "type": "diting",
            "binary": str(fake_diting),
            "expected_version": "0.18.1",
        },
    )
    assert isinstance(provider, DitingProvider)
    assert provider.launches_local_browser(provider.config) is True
    assert provider.validate() == []

    identity = provider.implementation_identity()
    assert identity["engine"] == "diting"
    assert identity["reported_version"] == "diting 0.18.1"
    assert identity["binary_sha256"] == hashlib.sha256(fake_diting.read_bytes()).hexdigest()
    assert identity["version_probe_error"] is None
    check_reported_version("diting", identity, "0.18.1")

    mismatch = DitingProvider(
        "diting",
        {
            "type": "diting",
            "binary": str(fake_diting),
            "expected_version": "0.19.0",
        },
    )
    errors = mismatch.validate()
    assert any("expected version 0.19.0" in item for item in errors)


def test_validate_rejects_bad_configuration(fake_diting: Path):
    missing = DitingProvider("diting", {"type": "diting", "binary": ""})
    assert any("binary" in item for item in missing.validate())

    bad = DitingProvider(
        "diting",
        {
            "type": "diting",
            "binary": str(fake_diting),
            "render_tier": "invalid",
            "format": "pdf",
            "wait_until": "forever",
            "max_bytes": 0,
            "max_chars": -1,
            "allow_private_network": "yes",
            "sanitize": "true",
            "network_policy": "other",
        },
    )
    errors = set(bad.validate())
    assert {
        "render_tier",
        "format",
        "wait_until",
        "max_bytes",
        "max_chars",
        "allow_private_network",
        "sanitize",
        "network_policy",
    } <= errors


def test_validate_requires_sandbox_exec_for_loopback_only(fake_diting: Path):
    provider = DitingProvider(
        "diting",
        {
            "type": "diting",
            "binary": str(fake_diting),
            "network_policy": "loopback_only",
        },
    )
    with patch("harness.web_fetch.providers.diting.sandbox_exec_available", return_value=False):
        assert "macos sandbox-exec for loopback_only network policy" in provider.validate()


@pytest.mark.parametrize("preserve_original_origin", [False, True])
def test_fetch_frozen_fixture_direct_and_proxy(
    fake_diting: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    preserve_original_origin: bool,
):
    record_path = tmp_path / "captured.json"
    monkeypatch.setenv("FAKE_DITING_RECORD", str(record_path))
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")

    with fixture_server(
        [FROZEN_RECORD],
        preserve_original_origin=preserve_original_origin,
    ) as (endpoint, ca_cert):
        config = {
            "type": "diting",
            "binary": str(fake_diting),
            "allow_private_network": True,
            "ca_cert": str(ca_cert),
        }
        if preserve_original_origin:
            config["http_proxy"] = endpoint
            target_url = FROZEN_RECORD["url"]
        else:
            target_url = f"{endpoint}/case/{FROZEN_RECORD['track_id']}"
        if sandbox_exec_available():
            config["network_policy"] = "loopback_only"

        provider = DitingProvider("diting", config)
        assert provider.validate() == []
        result = provider.fetch(_case(target_url), timeout=15)

    assert result.ok is True, result.error_message
    assert result.status_code == 200
    assert result.final_url == target_url
    assert result.title == "Frozen Smoke Article"
    assert f"Fetched {len(FROZEN_HTML.encode('utf-8'))} bytes" in result.content
    assert result.metadata["extractor"] == "diting_native_markdown"
    assert result.metadata["output_contract"] == "markdown"
    assert result.metadata["upstream_status"] == 200
    assert result.metadata["reported_version"] == "diting 0.18.1"

    captured = json.loads(record_path.read_text(encoding="utf-8"))
    assert captured["argv"] == ["mcp", "--allow-private-network"]
    assert captured["call_args"]["format"] == "markdown"
    assert captured["call_args"]["render_tier"] == "browser"
    assert captured["call_args"]["max_chars"] == 0
    assert captured["call_args"]["auto_bypass_challenge"] is False
    assert captured["call_args"].get("use_proxy", False) is preserve_original_origin
    assert captured["env"]["DITING_NO_PLUGINS"] == "1"
    assert captured["env"]["DITING_STORE"] == "0"
    assert captured["env"]["DITING_EPHEMERAL"] == "1"
    assert captured["env"]["DITING_DISABLE_CDP"] == "1"
    assert captured["env"]["HTTP_PROXY"] is None
    assert captured["env"]["SSL_CERT_FILE"] == str(ca_cert)
    assert captured["env"]["DITING_DATA_DIR"]
    assert not Path(captured["env"]["DITING_DATA_DIR"]).exists()
    if preserve_original_origin:
        assert captured["env"]["DITING_PROXY"] == endpoint
        assert captured["env"]["DITING_PROXY_MODE"] == "all"
    else:
        assert captured["env"]["DITING_PROXY"] is None


@pytest.mark.parametrize(
    ("mode", "expected_error_type", "expected_status", "extra_config"),
    [
        ("http_404", "http_error", 404, {}),
        ("tool_timeout", "timeout", None, {}),
        ("rpc_error", "tool_error", None, {}),
        ("invalid_json", "worker_error", None, {}),
        ("crash", "worker_error", None, {}),
        ("oversized", "output_too_large", None, {"max_bytes": 512}),
        ("oversized_stderr_fast_exit", "output_too_large", None, {"max_bytes": 512}),
    ],
)
def test_fetch_error_envelopes(
    fake_diting: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    expected_error_type: str,
    expected_status: int | None,
    extra_config: dict,
):
    monkeypatch.setenv("FAKE_DITING_MODE", mode)
    provider = DitingProvider(
        "diting",
        {"type": "diting", "binary": str(fake_diting), **extra_config},
    )
    result = provider.fetch(_case("https://example.test/page"), timeout=10)
    assert result.ok is False
    assert result.error_type == expected_error_type
    assert result.status_code == expected_status
    if mode == "http_404":
        assert "Frozen Smoke Article" in result.content
        assert result.metadata["upstream_status"] == 404
    if mode == "tool_timeout":
        assert result.metadata["api_http_status"] == 504
    if mode == "oversized_stderr_fast_exit":
        assert result.metadata["stderr_truncated"] is True
        assert result.metadata["stderr_bytes"] > 512


def test_relative_explicit_binary_path_resolves_and_executes_local_file(
    fake_diting: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    local_bin = tmp_path / "local-diting"
    local_bin.write_text(fake_diting.read_text(encoding="utf-8"), encoding="utf-8")
    local_bin.chmod(0o755)
    decoy_dir = tmp_path / "path_decoy"
    decoy_dir.mkdir()
    decoy_bin = decoy_dir / "local-diting"
    decoy_bin.write_text(
        f"#!{sys.executable}\nimport sys\nprint('diting 9.9.9')\nsys.exit(42)\n",
        encoding="utf-8",
    )
    decoy_bin.chmod(0o755)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f"{decoy_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_DITING_MODE", "http_404")

    provider = DitingProvider("diting", {"type": "diting", "binary": "./local-diting"})
    assert provider.validate() == []
    identity = provider.implementation_identity()
    assert identity["reported_version"] == "diting 0.18.1"
    assert identity["binary_sha256"] == hashlib.sha256(local_bin.read_bytes()).hexdigest()

    result = provider.fetch(_case("https://example.test/relative"), timeout=10)
    assert result.status_code == 404
    assert result.error_type == "http_error"


def test_oversized_url_does_not_block_past_deadline_on_non_reading_child(
    fake_diting: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("FAKE_DITING_MODE", "sleep")
    provider = DitingProvider("diting", {"type": "diting", "binary": str(fake_diting)})
    oversized_url = "https://example.test/" + ("a" * 200_000)
    started = time.monotonic()
    result = provider.fetch(_case(oversized_url), timeout=0.35)
    elapsed = time.monotonic() - started
    assert result.ok is False
    assert result.error_type == "timeout"
    assert elapsed < 3.0


def test_cold_slow_version_probe_respects_fetch_deadline_and_cancel(
    fake_diting: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("FAKE_DITING_VERSION_SLEEP", "5")
    cold_timeout_provider = DitingProvider(
        "diting", {"type": "diting", "binary": str(fake_diting)}
    )
    started = time.monotonic()
    result = cold_timeout_provider.fetch(
        _case("https://example.test/slow-probe"), timeout=0.35
    )
    elapsed = time.monotonic() - started
    assert result.ok is False
    assert result.error_type == "timeout"
    assert elapsed < 2.0
    assert not hasattr(cold_timeout_provider, "_implementation_identity")

    cold_cancel_provider = DitingProvider(
        "diting", {"type": "diting", "binary": str(fake_diting)}
    )
    cold_cancel_provider.begin_call()
    timer = threading.Timer(0.15, cold_cancel_provider.cancel)
    timer.start()
    try:
        started = time.monotonic()
        cancelled = cold_cancel_provider.fetch(
            _case("https://example.test/cancel-probe"), timeout=5.0
        )
        elapsed = time.monotonic() - started
    finally:
        timer.cancel()
    assert cancelled.ok is False
    assert cancelled.error_type == "timeout"
    assert elapsed < 2.0
    assert not hasattr(cold_cancel_provider, "_implementation_identity")


def test_fetch_timeout_and_cancel_stops_process(
    fake_diting: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("FAKE_DITING_MODE", "sleep")
    provider = DitingProvider("diting", {"type": "diting", "binary": str(fake_diting)})
    started = time.monotonic()
    result = provider.fetch(_case("https://example.test/slow"), timeout=0.3)
    elapsed = time.monotonic() - started
    assert result.ok is False
    assert result.error_type == "timeout"
    assert elapsed < 3.0

    provider.begin_call()
    timer = threading.Timer(0.15, provider.cancel)
    timer.start()
    try:
        started = time.monotonic()
        cancelled = provider.fetch(_case("https://example.test/cancel"), timeout=5.0)
        elapsed = time.monotonic() - started
    finally:
        timer.cancel()
    assert cancelled.ok is False
    assert cancelled.error_type == "timeout"
    assert elapsed < 3.0


def test_run_frozen_cohort_with_diting_adapter(fake_diting: Path, tmp_path: Path):
    if not sandbox_exec_available():
        pytest.skip("loopback_only frozen cohort requires macOS sandbox-exec")

    dataset = tmp_path / "frozen.jsonl"
    dataset.write_text(json.dumps(FROZEN_RECORD) + "\n", encoding="utf-8")
    digest = hashlib.sha256(dataset.read_bytes()).hexdigest()
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"case_count": 1}), encoding="utf-8")
    provider_config = tmp_path / "providers.json"
    provider_config.write_text(
        json.dumps({
            "providers": {
                "diting": {
                    "type": "diting",
                    "engine": "diting",
                    "binary": str(fake_diting),
                    "label": "Diting",
                }
            }
        }),
        encoding="utf-8",
    )
    output = tmp_path / "run-output"
    args = argparse.Namespace(
        provider="diting",
        dataset=dataset,
        case_ids_file=None,
        expected_dataset_sha256=digest,
        profile=profile,
        provider_config=provider_config,
        env_file=None,
        output=output,
        timeout=15.0,
        max_failure_retries=0,
        expected_version="0.18.1",
        official_scorer_commit=None,
        preserve_original_origin=False,
        limit=None,
    )
    run_frozen_cohort(BENCHMARKS.get("webmainbench"), args)

    execution = json.loads((output / "execution.json").read_text(encoding="utf-8"))
    assert execution["provider"] == "diting"
    assert execution["implementation_identity"]["reported_version"] == "diting 0.18.1"
    rows = [
        json.loads(line)
        for line in (output / "results.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(rows) == 1
    assert rows[0]["ok"] is True
    assert rows[0]["track_id"] == FROZEN_RECORD["track_id"]
    artifact = (output / rows[0]["artifact_path"]).read_text(encoding="utf-8")
    assert "Frozen Smoke Article" in artifact


@pytest.mark.parametrize("preserve_original_origin", [False, True])
def test_diting_live_frozen_html_smoke(preserve_original_origin: bool):
    """Runnable frozen-HTML smoke test when a real Diting binary is installed."""
    configured = os.environ.get("DITING_BINARY")
    binary = (
        str(Path(configured).expanduser())
        if configured
        else shutil.which("diting")
    )
    if not binary or not Path(binary).is_file():
        pytest.skip("Set DITING_BINARY or install diting on PATH to run live smoke test")

    with fixture_server(
        [FROZEN_RECORD],
        preserve_original_origin=preserve_original_origin,
    ) as (endpoint, ca_cert):
        config: dict = {
            "type": "diting",
            "binary": binary,
            "allow_private_network": True,
            "ca_cert": str(ca_cert),
        }
        if preserve_original_origin:
            config["http_proxy"] = endpoint
            target_url = FROZEN_RECORD["url"]
        else:
            target_url = f"{endpoint}/case/{FROZEN_RECORD['track_id']}"
        if sandbox_exec_available():
            config["network_policy"] = "loopback_only"

        provider = DitingProvider("diting", config)
        assert provider.validate() == []
        result = provider.fetch(_case(target_url), timeout=30)

    assert result.ok is True, result.error_message
    assert result.status_code == 200
    assert "Frozen Smoke Article" in result.content
    assert "inline-js-rendered" in result.content
    assert "inline_code()" in result.content
    assert "Site Nav" not in result.content
    assert "Copyright Notice" not in result.content
