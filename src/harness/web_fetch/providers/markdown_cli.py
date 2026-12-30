"""Pinned local Web Fetch CLI comparison. No provider-supplied command templates."""

import base64
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from harness.process_ownership import ProcessCleanupError, owned_environment
from harness.web_fetch.markdown_delivery import CALL_SECONDS
from harness.web_fetch.models import ProviderResult, report_family
from harness.web_fetch.native_routes import native_input
from harness.web_fetch.providers.base import (
    PROCESS_EXIT_GRACE_SECONDS,
    Provider,
    await_owned_process_exit,
    terminate_owned_process_tree,
)
from lexbench_webfetch.paths import validate_http_url

METHODS = Path(__file__).resolve().parents[1] / "data" / "markdown-cli.json"


CONVERTER = METHODS.with_name("html-markdown.json")


def retain_streams(metadata, stdout, stderr):
    """Preserve the browser evidence separately from the scored document."""
    if stdout:
        metadata.update(
            _raw_stdout_b64=base64.b64encode(stdout).decode("ascii"),
            raw_stdout_sha256=hashlib.sha256(stdout).hexdigest(),
        )
    if stderr:
        metadata.update(
            _diagnostic_log_b64=base64.b64encode(stderr).decode("ascii"),
            diagnostic_log_sha256=hashlib.sha256(stderr).hexdigest(),
            diagnostic_log_bytes=len(stderr),
        )


class MarkdownCliProvider(Provider):
    capability_flags = frozenset({"local_network", "ignores_minimum_text_fragments"})

    def __init__(self, name, config):
        super().__init__(name, config)
        if set(config) - {"type", "binary", "engine", "label"}:
            raise ValueError("Only pinned CLI settings are supported")
        self.engine = config.get("engine", "")
        self.method = json.loads(METHODS.read_bytes()).get(self.engine, {})
        if self.engine == "chromium" and os.getenv("WEBSTONE_CHROMIUM_SANDBOX") == "container":
            self.method["flags"].append("--no-sandbox")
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
        self._stop_active = None
        self._verified = None
        self._cancelled = threading.Event()

    def validate(self):
        if not self.method:
            return ["Missing engine"]
        path = shutil.which(self.binary)
        if not path:
            return ["Missing CLI binary"]
        path = Path(path).resolve()
        if self.converter and not shutil.which("node"):
            return ["Node.js is required for HTML conversion"]
        if self.engine != "kitesurf-local":
            option = "version" if self.engine == "lightpanda" else "--version"
            try:
                version = (
                    subprocess.check_output(
                        [str(path), option], stderr=subprocess.STDOUT, timeout=10
                    )
                    .decode("utf-8")
                    .split()
                )
            except (OSError, subprocess.SubprocessError, UnicodeError):
                return ["Could not determine CLI version"]
            if not version or version[-1].removeprefix("v") != self.method["version"]:
                return ["CLI version does not match the selected release"]
            with path.open("rb") as stream:
                self.method["binary_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        self.binary = str(path)
        self._verified = path.stat()
        self._implementation_identity = {k: v for k, v in self.method.items() if k != "arguments"}
        if self.engine == "kitesurf-local":
            identity = self._implementation_identity
            for key in ("version", "image"):
                identity["configured_" + key] = identity.pop(key)
            identity["identity_status"] = "unverified"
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
        try:
            process, raw, stderr = self._run(command, deadline)
        except subprocess.TimeoutExpired as exc:
            meta = {**self._implementation_identity, "engine": self.engine}
            retain_streams(meta, exc.output, exc.stderr)
            return ProviderResult(False, "", error_type="timeout", metadata=meta)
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
        retain_streams(meta, raw, stderr)
        if process.returncode or not raw.strip():
            return ProviderResult(
                False,
                "",
                error_type="cli_exit" if process.returncode else "empty",
                error_message=f"CLI exited with status {process.returncode}"
                if process.returncode
                else "CLI returned no output",
                metadata=meta,
            )
        try:
            if self.converter:
                preset = self.converter["categories"][report_family(vars(request))]
                meta["converter_options"] = self.converter["presets"][preset]
                if not raw.lstrip().startswith(b"<"):
                    return ProviderResult(False, "", error_type="expected_html", metadata=meta)
                raw = self.convert_html(raw, preset, deadline)
            return ProviderResult(True, raw.decode("utf-8"), metadata=meta)
        except subprocess.TimeoutExpired:
            return ProviderResult(False, "", error_type="timeout", metadata=meta)
        except subprocess.CalledProcessError:
            return ProviderResult(False, "", error_type="conversion_failed", metadata=meta)
        except UnicodeDecodeError:
            return ProviderResult(False, "", error_type="invalid_utf8", metadata=meta)

    def convert_html(self, raw, preset, deadline):
        cmd = ["node", str(Path(__file__).with_name("shared_markdown.cjs")), str(preset)]
        process, output, _ = self._run(cmd, deadline, raw)
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, cmd)
        return output

    def _run(self, command, deadline, data=None):
        if self._cancelled.is_set() or time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired(command, 0)
        owner, environment = owned_environment()
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            env=environment,
        )
        process._webstone_owner = owner

        # Cancellation and the worker can reach cleanup at the same deadline.
        # Concurrent process scans can see each other's short-lived inspectors.
        cleanup_lock = threading.Lock()
        stopped = None

        def stop():
            nonlocal stopped
            with cleanup_lock:
                if stopped is None:
                    stopped = terminate_owned_process_tree(process)
                return stopped

        self._stop_active = stop
        try:
            if self._cancelled.is_set():
                raise subprocess.TimeoutExpired(command, 0)
            out, err = process.communicate(data, timeout=max(0, deadline - time.monotonic()))
            if self._cancelled.is_set():
                raise subprocess.TimeoutExpired(command, 0)
            return process, out, err
        finally:
            # The launcher may have exited while detached browser processes remain.
            try:
                confirmed = stop()
                await_owned_process_exit(process)
                if not confirmed:
                    reason = getattr(process, "_webstone_cleanup_failure", None)
                    message = "Could not confirm CLI process cleanup"
                    raise ProcessCleanupError(f"{message} ({reason})" if reason else message)
            finally:
                self._stop_active = None

    @property
    def cancellation_cleanup_seconds(self):
        return PROCESS_EXIT_GRACE_SECONDS

    def begin_call(self):
        self._cancelled.clear()

    def cancel(self):
        self._cancelled.set()
        stop = self._stop_active
        if stop is not None:
            stop()
