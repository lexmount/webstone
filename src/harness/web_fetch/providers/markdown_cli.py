"""Pinned local Web Fetch CLI comparison. No provider-supplied command templates."""

import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path

from harness.web_fetch.markdown_delivery import CALL_SECONDS
from harness.web_fetch.models import ProviderResult, report_family
from harness.web_fetch.native_routes import native_input
from harness.web_fetch.providers.base import (
    Provider,
    await_owned_process_exit,
    terminate_owned_process_tree,
)
from lexbench_webfetch.paths import validate_http_url

METHODS = Path(__file__).resolve().parents[1] / "data" / "markdown-cli.json"


CONVERTER = METHODS.with_name("html-markdown.json")


def convert_html(raw, preset, timeout):
    cmd = ["node", str(Path(__file__).with_name("shared_markdown.cjs")), str(preset)]
    return subprocess.run(cmd, input=raw, capture_output=True, timeout=timeout, check=True).stdout


class MarkdownCliProvider(Provider):
    allow_failure_retries = False
    capability_flags = frozenset({"local_network", "ignores_minimum_text_fragments"})

    def __init__(self, name, config):
        super().__init__(name, config)
        if set(config) - {"type", "binary", "engine", "label"}:
            raise ValueError("Only pinned CLI settings are supported")
        self.engine = config.get("engine", "")
        self.method = json.loads(METHODS.read_bytes()).get(self.engine, {})
        if self.engine and self.method.get("output") != "markdown":
            raise ValueError("No native Markdown CLI")
        self.binary = config.get("binary") or (
            "moli" if self.engine == "moli-webfetch" else self.engine
        )
        if self.engine == "kitesurf-local":
            self.binary = "node"
        self.converter = (
            json.loads(CONVERTER.read_bytes()) if self.method.get("converter") else None
        )
        self._active = None
        self._verified = None

    def validate(self):
        if not self.method:
            return ["Missing engine"]
        path = shutil.which(self.binary)
        if not path:
            return ["Missing CLI binary"]
        path = Path(path).resolve()
        if self.converter and not shutil.which("node"):
            return ["Node.js is required for HTML conversion"]
        if (
            "binary_sha256" in self.method
            and hashlib.sha256(path.read_bytes()).hexdigest() != self.method["binary_sha256"]
        ):
            return ["CLI binary does not match the measured release"]
        self.binary = str(path)
        self._verified = path.stat()
        self._implementation_identity = {k: v for k, v in self.method.items() if k != "arguments"}
        return []

    def check_markdown_request(self, case, timeout):
        if timeout != CALL_SECONDS:
            raise ValueError("Expected the common 45-second deadline")
        self.command(case)

    def command(self, case):
        validate_http_url(case.url)
        family = report_family(vars(case))
        if self.engine == "kitesurf-local":
            return [
                self.binary,
                str(Path(__file__).with_name("kitesurf_html.cjs")),
                case.url,
                *([case.target_language] if case.target_language else []),
            ]
        if self.engine == "chromium":
            return [
                self.binary,
                *self.method["flags"],
                *(["--accept-lang=" + case.target_language] if case.target_language else []),
                case.url,
            ]
        args = list(self.method["arguments"][family])
        if self.engine == "diting":
            args.insert(1, case.url)
        else:
            lang = {"moli-webfetch": "--accept-lang", "lightpanda": "--locale"}.get(self.engine)
            if lang and case.target_language:
                args.extend([lang, case.target_language])
            args.append(case.url)
        return [self.binary, *args]

    def fetch(self, case, timeout):
        if case.task_kind == "file":
            return ProviderResult(False, "", error_type="unsupported_file")
        if self._verified is None or self._verified != Path(self.binary).stat():
            if self.validate():
                raise ValueError("Unverified Markdown CLI")
        request = native_input(case)
        command = self.command(request)
        deadline = time.monotonic() + min(timeout, CALL_SECONDS)
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        self._active = process
        try:
            raw, stderr = process.communicate(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            self.cancel()
            await_owned_process_exit(process)
            return ProviderResult(False, "", error_type="timeout")
        finally:
            self._active = None
        meta = {
            **self._implementation_identity,
            "engine": self.engine,
            "arguments": self.method.get("arguments", {}).get(
                report_family(vars(request)), self.method.get("flags", [])
            ),
            "exit_code": process.returncode,
            "stderr_bytes": len(stderr),
            "stdout_bytes": len(raw),
        }
        if process.returncode or not raw.strip():
            return ProviderResult(
                False, "", error_type="cli_exit" if process.returncode else "empty", metadata=meta
            )
        try:
            if self.converter:
                preset = self.converter["categories"][report_family(vars(request))]
                meta["converter_options"] = self.converter["presets"][preset]
                if not raw.lstrip().startswith(b"<"):
                    return ProviderResult(False, "", error_type="expected_html", metadata=meta)
                raw = convert_html(raw, preset, max(0, deadline - time.monotonic()))
            return ProviderResult(True, raw.decode("utf-8"), metadata=meta)
        except subprocess.TimeoutExpired:
            return ProviderResult(False, "", error_type="timeout", metadata=meta)
        except subprocess.CalledProcessError:
            return ProviderResult(False, "", error_type="conversion_failed", metadata=meta)
        except UnicodeDecodeError:
            return ProviderResult(False, "", error_type="invalid_utf8", metadata=meta)

    def cancel(self):
        if self._active is not None:
            terminate_owned_process_tree(self._active)
