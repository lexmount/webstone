"""Unit tests and frozen-HTML smoke tests for the Diting Web Fetch adapter."""

from __future__ import annotations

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
from harness.web_fetch.benchmarks import WebMainBench
from harness.web_fetch.cli import main
from harness.web_fetch.config import load_provider_config
from harness.web_fetch.frozen_inputs import check_reported_version, fixture_path, fixture_server
from harness.web_fetch.providers import build_provider
from harness.web_fetch.providers.diting import DitingProvider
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
        tool_name = msg["params"]["name"]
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

        if tool_name == "diting_download":
            dl_dir = os.environ.get("DITING_DOWNLOAD_DIR") or os.environ.get("DITING_DATA_DIR")
            record_path = os.environ.get("FAKE_DITING_RECORD")
            if record_path:
                with open(record_path, "w", encoding="utf-8") as handle:
                    json.dump({{
                        "argv": args,
                        "tool_name": tool_name,
                        "call_args": call_args,
                        "env": {{
                            "DITING_DATA_DIR": os.environ.get("DITING_DATA_DIR"),
                            "DITING_DOWNLOAD_DIR": os.environ.get("DITING_DOWNLOAD_DIR"),
                        }},
                    }}, handle)
            if mode == "download_escape":
                out_path = os.environ["FAKE_DITING_ESCAPE_PATH"]
                size = 5
            elif mode == "download_symlink":
                link_path = os.path.join(dl_dir, "escape.bin")
                os.symlink(os.environ["FAKE_DITING_ESCAPE_PATH"], link_path)
                out_path = link_path
                size = 5
            elif mode == "download_dir_symlink":
                actual_dir = os.path.join(dl_dir, "actual")
                os.makedirs(actual_dir, exist_ok=True)
                actual_file = os.path.join(actual_dir, "sample.png")
                raw_bytes = b"\\x89PNG\\r\\n\\x1a\\n" + b"FAKEPNGDATA" * 3
                with open(actual_file, "wb") as handle:
                    handle.write(raw_bytes)
                link_dir = os.path.join(dl_dir, "link")
                os.symlink(actual_dir, link_dir)
                out_path = os.path.join(link_dir, "sample.png")
                size = len(raw_bytes)
            elif mode == "download_oversized":
                out_path = os.path.join(dl_dir, "big.bin")
                with open(out_path, "wb") as handle:
                    handle.write(b"x" * 2048)
                size = 2048
            else:
                out_path = os.path.join(dl_dir, "sample.png")
                raw_bytes = b"\\x89PNG\\r\\n\\x1a\\n" + b"FAKEPNGDATA" * 3
                with open(out_path, "wb") as handle:
                    handle.write(raw_bytes)
                size = len(raw_bytes)
            payload = {{
                "url": call_args["url"],
                "path": out_path,
                "filename": os.path.basename(out_path),
                "size_bytes": size,
                "content_type": "image/png",
                "sha256": "0" * 64,
                "resumed": False,
            }}
            print(json.dumps({{
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {{
                    "isError": False,
                    "content": [{{"type": "text", "text": json.dumps(payload)}}],
                }},
            }}), flush=True)
            continue

        if mode == "unicode_separators":
            payload = {{
                "url": call_args["url"],
                "title": "Line Sep",
                "content": "before\\u2028middle\\u2029after",
                "status": 200,
                "tier": call_args.get("render_tier", "browser"),
                "truncated": False,
            }}
            body_text = json.dumps(payload, ensure_ascii=False)
            sys.stdout.write(json.dumps({{
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {{
                    "isError": False,
                    "content": [{{"type": "text", "text": body_text}}],
                }},
            }}, ensure_ascii=False) + "\\n")
            sys.stdout.flush()
            continue

        if mode == "html_stub":
            record_path = os.environ.get("FAKE_DITING_RECORD")
            if record_path:
                with open(record_path, "w", encoding="utf-8") as handle:
                    json.dump(
                        {{"argv": args, "tool_name": tool_name, "call_args": call_args}},
                        handle,
                    )
            payload = {{
                "url": call_args["url"],
                "title": "Frozen Smoke Article",
                "content": (
                    "<html><body><h1>Frozen Smoke Article</h1>"
                    "<p>Main body paragraph</p></body></html>"
                ),
                "status": 200,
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
            continue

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


def test_validate_and_implementation_identity(fake_diting: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DITING_BINARY", str(fake_diting))
    config = load_provider_config(WebMainBench.default_provider_config)["diting"]
    provider = build_provider("diting", {**config, "expected_version": "0.18.1"})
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
            target_url = endpoint + fixture_path(FROZEN_RECORD["track_id"])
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


def test_run_frozen_cohort_with_diting_adapter(
    fake_diting: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    if not sandbox_exec_available():
        pytest.skip("loopback_only frozen cohort requires macOS sandbox-exec")

    dataset = tmp_path / "frozen.jsonl"
    dataset.write_text(json.dumps(FROZEN_RECORD) + "\n", encoding="utf-8")
    digest = hashlib.sha256(dataset.read_bytes()).hexdigest()
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"case_count": 1}), encoding="utf-8")
    monkeypatch.setenv("DITING_BINARY", str(fake_diting))
    output = tmp_path / "run-output"
    with pytest.raises(SystemExit) as exit_info:
        main([
            "run", "--benchmark", "webmainbench", "--providers", "diting",
            "--dataset", str(dataset), "--expected-dataset-sha256", digest,
            "--profile", str(profile), "--expected-version", "0.18.1",
            "--preserve-original-origin", "--output", str(output),
        ])
    assert exit_info.value.code == 0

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
            target_url = endpoint + fixture_path(FROZEN_RECORD["track_id"])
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


def test_extract_response_message_preserves_unicode_line_separators(
    fake_diting: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("FAKE_DITING_MODE", "unicode_separators")
    provider = DitingProvider("diting", {"type": "diting", "binary": str(fake_diting)})
    result = provider.fetch(_case("https://example.test/unicode-sep"), timeout=10)
    assert result.ok is True, result.error_message
    assert result.content == "before\u2028middle\u2029after"
    assert result.metadata["answer_format"] == "markdown"


def test_fetch_forwards_new_options_and_sets_answer_format(
    fake_diting: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    record_path = tmp_path / "captured.json"
    monkeypatch.setenv("FAKE_DITING_MODE", "html_stub")
    monkeypatch.setenv("FAKE_DITING_RECORD", str(record_path))
    provider = DitingProvider(
        "diting",
        {
            "type": "diting",
            "binary": str(fake_diting),
            "uniform_native_parameters": True,
            "category_options": {
                "dynamic": {
                    "format": "html",
                    "render_tier": "browser",
                    "wait_until": "domstable",
                    "layout": True,
                    "disable_css": True,
                    "viewport": {"width": 1920, "height": 6000},
                    "wait_ms": 1500,
                    "timeout_ms": 42000,
                }
            },
        },
    )
    assert provider.validate() == []
    dynamic_case = EvalCase(
        id="dyn-001",
        name="Dynamic",
        url="https://example.test/dyn",
        category="dynamic",
        track="dynamic",
        task_kind="body",
        expected_any=["Frozen Smoke Article"],
        source_benchmark={"input_media_kind": "html_page"},
    )
    result = provider.fetch(dynamic_case, timeout=45)
    assert result.ok is True, result.error_message
    assert result.metadata["answer_format"] == "html"
    assert result.metadata["output_contract"] == "html"
    assert result.metadata["extractor"] == "diting_native_html"
    captured = json.loads(record_path.read_text(encoding="utf-8"))
    assert captured["tool_name"] == "diting_fetch"
    assert captured["call_args"]["format"] == "html"
    assert captured["call_args"]["wait_until"] == "domstable"
    assert captured["call_args"]["layout"] is True
    assert captured["call_args"]["disable_css"] is True
    assert captured["call_args"]["viewport"] == {"width": 1920, "height": 6000}
    assert captured["call_args"]["wait_ms"] == 1500
    assert captured["call_args"]["timeout_ms"] == 42000
    assert captured["call_args"]["auto_bypass_challenge"] is False


def test_file_task_routes_through_diting_download_and_guards_path(
    fake_diting: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    record_path = tmp_path / "dl-captured.json"
    monkeypatch.setenv("FAKE_DITING_RECORD", str(record_path))
    provider = DitingProvider("diting", {"type": "diting", "binary": str(fake_diting)})
    file_case = EvalCase(
        id="file-001",
        name="Sample PNG",
        url="https://example.test/sample.png",
        category="media_file",
        track="image",
        task_kind="file",
        expected_any=[],
        source_benchmark={"input_media_kind": "direct_image"},
    )
    result = provider.fetch(file_case, timeout=10)
    assert result.ok is True, result.error_message
    assert result.content == ""
    assert len(result.files) == 1
    assert result.files[0]["data"].startswith(b"\x89PNG\r\n\x1a\n")
    assert result.metadata["extractor"] == "diting_native_download"
    assert result.metadata["output_contract"] == "original_file_bytes"
    captured = json.loads(record_path.read_text(encoding="utf-8"))
    assert captured["tool_name"] == "diting_download"
    assert captured["env"]["DITING_DOWNLOAD_DIR"] == captured["env"]["DITING_DATA_DIR"]
    assert not Path(captured["env"]["DITING_DOWNLOAD_DIR"]).exists()

    outside = tmp_path / "secret.txt"
    outside.write_bytes(b"secret")
    monkeypatch.setenv("FAKE_DITING_ESCAPE_PATH", str(outside))
    for mode in ("download_escape", "download_symlink", "download_dir_symlink"):
        monkeypatch.setenv("FAKE_DITING_MODE", mode)
        escaped = provider.fetch(file_case, timeout=10)
        assert escaped.ok is False
        assert escaped.error_type == "worker_error"
        assert escaped.files == []

    monkeypatch.setenv("FAKE_DITING_MODE", "download_oversized")
    small_provider = DitingProvider(
        "diting",
        {"type": "diting", "binary": str(fake_diting), "max_bytes": 512},
    )
    oversized = small_provider.fetch(file_case, timeout=10)
    assert oversized.ok is False
    assert oversized.error_type == "output_too_large"
    assert oversized.files == []


def test_validate_rejects_bad_category_options_and_native_constraints(fake_diting: Path):
    not_native = DitingProvider(
        "diting",
        {
            "type": "diting",
            "binary": str(fake_diting),
            "category_options": {"web": {"format": "markdown"}},
        },
    )
    assert "category_options requires uniform_native_parameters" in not_native.validate()

    bad = DitingProvider(
        "diting",
        {
            "type": "diting",
            "binary": str(fake_diting),
            "uniform_native_parameters": True,
            "auto_bypass_challenge": True,
            "expected_binary_sha256": "not-a-hash",
            "category_options": {
                "web": {"js_extract": "document.title"},
                "dynamic": {
                    "viewport": {"width": 0, "height": 100},
                    "wait_ms": 100,
                    "wait_secs": 1,
                },
                "media_file": {"format": "html"},
            },
        },
    )
    errors = bad.validate()
    assert any("auto_bypass_challenge" in err for err in errors)
    assert "expected_binary_sha256" in errors
    assert any("category_options.web unsupported keys" in err for err in errors)
    assert "category_options.dynamic.viewport" in errors
    assert any("mutually exclusive" in err for err in errors)
    assert any("category_options.media_file unsupported keys" in err for err in errors)

    wrong_hash = DitingProvider(
        "diting",
        {
            "type": "diting",
            "binary": str(fake_diting),
            "expected_binary_sha256": "0" * 64,
        },
    )
    assert any("Diting binary SHA-256" in err for err in wrong_hash.validate())


def test_uniform_native_run_evaluation_and_saved_answer_replay(
    fake_diting: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from harness.web_fetch import network_preflight
    from harness.web_fetch.config import load_dataset
    from harness.web_fetch.native_routes import (
        verify_native_route_contract,
        verify_saved_native_answer,
    )
    from harness.web_fetch.retrieval_hints import NATIVE_RETRIEVAL_HINTS
    from harness.web_fetch.runner import run_evaluation

    monkeypatch.setattr(
        network_preflight,
        "inspect_system_dns",
        lambda urls: {
            "schema_version": 1,
            "hosts": [
                {
                    "host": "example.test",
                    "addresses": ["93.184.215.14"],
                    "synthetic": False,
                    "non_public": False,
                }
            ],
            "usable_for_guarded_local_comparison": True,
        },
    )
    monkeypatch.setenv("FAKE_DITING_MODE", "html_stub")
    raw_png = b"\x89PNG\r\n\x1a\n" + b"FAKEPNGDATA" * 3
    png_sha = hashlib.sha256(raw_png).hexdigest()
    dataset_path = tmp_path / "dataset.json"
    dataset = {
        "tool": "web_fetch",
        "id": "diting-native-synthetic",
        "cases": [
            {
                "id": "case-html",
                "name": "HTML Case",
                "url": "https://example.test/page",
                "category": "dynamic",
                "track": "dynamic",
                "task_kind": "body",
                "retrieval_hints": dict(NATIVE_RETRIEVAL_HINTS),
                "source_benchmark": {"input_media_kind": "html_page"},
                "expected_any": ["Frozen Smoke Article"],
                "min_content_chars": 1,
            },
            {
                "id": "case-file",
                "name": "PNG File Case",
                "url": "https://example.test/sample.png",
                "category": "media_file",
                "track": "image",
                "task_kind": "file",
                "source_benchmark": {"input_media_kind": "direct_image"},
                "source_verification": {
                    "mime": "image/png",
                    "file_sha256": png_sha,
                },
                "expected_any": [],
                "min_content_chars": 0,
            },
        ],
        "comparison": {"kind": "web_fetch_diagnostic", "evidence_state": "diagnostic"},
    }
    dataset_path.write_text(json.dumps(dataset), encoding="utf-8")
    provider = DitingProvider(
        "diting",
        {
            "type": "diting",
            "binary": str(fake_diting),
            "uniform_native_parameters": True,
            "expected_binary_sha256": hashlib.sha256(fake_diting.read_bytes()).hexdigest(),
            "category_options": {
                "dynamic": {
                    "format": "html",
                    "render_tier": "browser",
                    "wait_until": "domstable",
                    "layout": True,
                    "viewport": {"width": 1920, "height": 6000},
                    "wait_ms": 1500,
                    "timeout_ms": 42000,
                },
                "media_file": {},
            },
        },
    )
    providers_path = tmp_path / "providers.json"
    providers_path.write_text(
        json.dumps({"providers": {provider.name: provider.config}}),
        encoding="utf-8",
    )
    meta, cases = load_dataset(dataset_path)
    output_dir = tmp_path / "native-run"
    records, _ = run_evaluation(
        output_dir=output_dir,
        dataset_meta=meta,
        dataset_path=dataset_path,
        cases=cases,
        providers=[provider],
        provider_config_path=providers_path,
        runs=1,
        timeout=45,
        delay=0,
        reference_policy="frozen_existing",
    )
    assert len(records) == 2
    assert all(row["ok"] for row in records)
    by_id = {row["case_id"]: row for row in records}
    assert by_id["case-html"]["provider_metadata"]["answer_format"] == "html"
    assert by_id["case-file"]["provider_metadata"]["file_evaluation"]["pass"] is True

    manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["native_routes_required"] is True
    assert not manifest["native_route_errors"]
    verify_native_route_contract(output_dir, manifest, dataset, records)
    for record in records:
        verify_saved_native_answer(output_dir, record)


def test_diting_method_profile_resolution_and_override(
    fake_diting: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from harness.web_fetch import method_profiles

    profiles = json.loads(method_profiles.PROFILE_PATH.read_bytes())["profiles"]
    diting_profiles = [p for p in profiles if p["id"] == "lexbench-web-fetch-v5.0.0-diting"]
    assert len(diting_profiles) == 1
    profile = diting_profiles[0]
    assert set(profile["provider_defaults"]["category_options"]) == {
        "web",
        "dynamic",
        "risk_control",
        "document",
        "web_media",
        "media_file",
        "challenge",
        "articles",
    }
    assert profile["provider_defaults"]["auto_bypass_challenge"] is False

    dataset_path = tmp_path / "v5-dataset.json"
    dataset = {"tool": "web_fetch", "id": "synthetic-v5", "cases": []}
    dataset_path.write_text(json.dumps(dataset), encoding="utf-8")
    dataset_digest = hashlib.sha256(dataset_path.read_bytes()).hexdigest()
    synthetic = {**profile, "dataset_sha256": [dataset_digest]}
    registry = tmp_path / "method-profiles.json"
    registry.write_text(
        json.dumps({"schema_version": 1, "profiles": [synthetic]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(method_profiles, "PROFILE_PATH", registry)

    # Unpinned config (e.g. WebMainBench default) keeps its original defaults.
    unpinned = build_provider("diting", {"type": "diting", "binary": str(fake_diting)})
    assert method_profiles.prepare_provider(unpinned, dataset, dataset_path) == (unpinned, None)

    # Pinned v0.19.0 auto-selects the profile and preserves per-category overrides.
    pinned = build_provider(
        "diting",
        {
            "type": "diting",
            "binary": str(fake_diting),
            "expected_version": "0.19.0",
            "category_options": {"articles": {"format": "html", "wait_ms": 2500}},
        },
    )
    resolved, timeout = method_profiles.prepare_provider(pinned, dataset, dataset_path)
    assert timeout == 45
    assert resolved.config["parameter_profile"] == "lexbench-web-fetch-v5.0.0-diting"
    assert resolved.config["uniform_native_parameters"] is True
    assert resolved.config["category_options"]["articles"]["wait_ms"] == 2500
    assert resolved.config["category_options"]["dynamic"]["layout"] is True
    assert resolved.config["category_options"]["dynamic"]["viewport"] == {
        "width": 1920,
        "height": 6000,
    }

    # Explicit profile with wrong expected_version fails validation before execution.
    monkeypatch.setenv("FAKE_DITING_VERSION", "diting 0.18.1")
    wrong_ver = build_provider(
        "diting",
        {
            "type": "diting",
            "binary": str(fake_diting),
            "expected_version": "0.18.1",
            "parameter_profile": "lexbench-web-fetch-v5.0.0-diting",
        },
    )
    resolved_wrong, _ = method_profiles.prepare_provider(wrong_ver, dataset, dataset_path)
    errors = resolved_wrong.validate()
    assert any("expected_version=0.19.0" in err for err in errors)


def test_diting_validate_rejects_unhashable_malformed_category_values(fake_diting: Path):
    provider = build_provider(
        "diting",
        {
            "type": "diting",
            "binary": str(fake_diting),
            "uniform_native_parameters": True,
            "network_policy": ["unrestricted"],
            "category_options": {
                "web": {
                    "format": [],
                    "render_tier": {"tier": "auto"},
                    "wait_until": ["done"],
                }
            },
        },
    )
    errors = provider.validate()
    assert "network_policy" in errors
    assert "category_options.web.format" in errors
    assert "category_options.web.render_tier" in errors
    assert "category_options.web.wait_until" in errors
