"""One-shot Diting native Markdown fetches over stdio MCP."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import selectors
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from harness.http_client import inner_timeout_budget
from harness.platform_capabilities import sandbox_exec_available, sandbox_exec_command
from harness.web_fetch.models import ProviderResult
from harness.web_fetch.network_dns import (
    native_process_dns_environment,
    validate_dns_mode,
    validate_native_dns_library,
)
from harness.web_fetch.providers.base import (
    Provider,
    await_owned_process_exit,
    terminate_owned_process_tree,
)
from harness.web_fetch.providers.headless import LOOPBACK_SANDBOX_PROFILE
from harness.web_fetch.providers.runtime_identity import require_expected_provider_versions
from lexbench_webfetch.models import EvalCase
from lexbench_webfetch.paths import validate_http_url

_MCP_PROTOCOL_VERSION = "2025-06-18"
_RENDER_TIERS = frozenset({"browser", "auto", "http"})
_OUTPUT_FORMATS = frozenset({"markdown", "text", "html", "citations"})
_WAIT_UNTIL_VALUES = frozenset({
    "domcontentloaded",
    "load",
    "networkidle",
    "domstable",
    "done",
})
_NETWORK_POLICIES = frozenset({"unrestricted", "loopback_only"})
_HTTP_ERROR_PREFIX = re.compile(r"^HTTP\s+(\d{3}):\s*(.*)$", re.DOTALL)
_ERROR_KIND_MAP = {
    "timeout": "timeout",
    "network": "network",
    "rate_limited": "rate_limit",
}
_STRIPPED_ENV_VARS = frozenset({
    "DITING_BIND",
    "DITING_PROXY",
    "DITING_PROXY_MODE",
    "DITING_INIT_SCRIPT",
    "DITING_SIGNER_GATE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
})


def _resolve_binary(configured: Any) -> str | None:
    if configured == "":
        return None
    target = os.path.expandvars(os.path.expanduser(str(configured or "diting")))
    if os.sep in target or (os.altsep and os.altsep in target):
        path = Path(target)
        return str(path.resolve()) if path.is_file() and os.access(path, os.X_OK) else None
    return shutil.which(target)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_mcp_tool_error(text: str) -> tuple[str, str, int | None]:
    api_status: int | None = None
    body = text.strip()
    match = _HTTP_ERROR_PREFIX.match(body)
    if match:
        api_status = int(match.group(1))
        body = match.group(2).strip()
    try:
        parsed = json.loads(body)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        kind = str(parsed.get("error_kind") or "")
        message = str(parsed.get("error") or body or "Diting tool call failed")
        if kind in _ERROR_KIND_MAP:
            return _ERROR_KIND_MAP[kind], message, api_status
        if api_status == 504:
            return "timeout", message, api_status
        if api_status == 429:
            return "rate_limit", message, api_status
        return "api_error" if api_status is not None else "tool_error", message, api_status
    if api_status == 504:
        return "timeout", body or "Diting timed out", api_status
    if api_status == 429:
        return "rate_limit", body or "Diting rate limited", api_status
    error_type = "api_error" if api_status is not None else "tool_error"
    return error_type, body or "Diting failed", api_status


def _extract_response_message(raw: bytes, request_id: int) -> dict[str, Any] | None:
    text = raw.decode("utf-8", "replace")
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            message = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("id") == request_id:
            return message
    return None


def _extract_tool_text(result: dict[str, Any]) -> str | None:
    content = result.get("content")
    if not isinstance(content, list):
        return None
    parts = [
        item["text"]
        for item in content
        if isinstance(item, dict)
        and item.get("type") == "text"
        and isinstance(item.get("text"), str)
    ]
    return "\n".join(parts) if parts else None


class DitingProvider(Provider):
    """Run one-shot Diting native Markdown fetches over stdio MCP."""

    capability_flags = frozenset({"local_network"})

    @classmethod
    def launches_local_browser(cls, config: dict[str, Any]) -> bool:
        return True

    def __init__(self, name: str, config: dict[str, Any]):
        super().__init__(name, config)
        self._process_lock = threading.Lock()
        self._active_process: subprocess.Popen[bytes] | None = None
        self._cancel_requested = False

    def begin_call(self) -> None:
        with self._process_lock:
            self._active_process = None
            self._cancel_requested = False

    def cancel(self) -> None:
        with self._process_lock:
            self._cancel_requested = True
            terminate_owned_process_tree(self._active_process)

    @property
    def cancellation_cleanup_seconds(self) -> float:
        return 1.0

    def _configuration_errors(self, binary: str | None) -> list[str]:
        errors: list[str] = []
        try:
            dns_mode = validate_dns_mode(self.config.get("dns_mode", "system"))
            if dns_mode == "public_doh":
                validate_native_dns_library(self.config.get("native_dns_library"))
        except ValueError as error:
            errors.append(str(error))
        if self.config.get("network_policy", "unrestricted") not in _NETWORK_POLICIES:
            errors.append("network_policy")
        elif (
            self.config.get("network_policy") == "loopback_only"
            and not sandbox_exec_available()
        ):
            errors.append("macos sandbox-exec for loopback_only network policy")
        if self.config.get("render_tier", "browser") not in _RENDER_TIERS:
            errors.append("render_tier")
        if self.config.get("format", "markdown") not in _OUTPUT_FORMATS:
            errors.append("format")
        wait_until = self.config.get("wait_until")
        if wait_until is not None and wait_until not in _WAIT_UNTIL_VALUES:
            errors.append("wait_until")
        max_bytes = self.config.get("max_bytes", 20_000_000)
        if not _is_int(max_bytes) or max_bytes <= 0:
            errors.append("max_bytes")
        max_chars = self.config.get("max_chars", 0)
        if not _is_int(max_chars) or max_chars < 0:
            errors.append("max_chars")
        for flag in ("allow_private_network", "auto_bypass_challenge", "full_document"):
            if flag in self.config and not isinstance(self.config[flag], bool):
                errors.append(flag)
        if (
            "sanitize" in self.config
            and self.config["sanitize"] is not None
            and not isinstance(self.config["sanitize"], bool)
        ):
            errors.append("sanitize")
        if not binary:
            errors.append("binary (set DITING_BINARY or install diting on PATH)")
        return errors

    def validate(self) -> list[str]:
        if hasattr(self, "_implementation_identity"):
            del self._implementation_identity
        binary = _resolve_binary(self.config.get("binary"))
        self._resolved_binary = binary
        errors = self._configuration_errors(binary)
        if not errors and self.config.get("expected_version") is not None:
            try:
                require_expected_provider_versions(
                    {self.name: self.implementation_identity(refresh=True)},
                    {self.name: self.config},
                )
            except ValueError as error:
                errors.append(str(error))
        return errors

    def _probe_version(
        self,
        binary: str,
        deadline: float | None = None,
    ) -> tuple[str | None, str | None, bool]:
        """Run `<binary> --version` under the active-process cancellation lifecycle.

        Returns `(reported_version, probe_error, interrupted)` where `interrupted`
        is True when aborted by the caller's fetch `deadline` or `cancel()`.
        """
        probe_cap = time.monotonic() + 5.0
        effective_deadline = min(deadline, probe_cap) if deadline is not None else probe_cap
        with self._process_lock:
            if self._cancel_requested:
                return None, "TimeoutExpired", True
        if deadline is not None and time.monotonic() >= deadline:
            return None, "TimeoutExpired", True

        try:
            with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
                process = subprocess.Popen(
                    [binary, "--version"],
                    stdin=subprocess.DEVNULL,
                    stdout=stdout,
                    stderr=stderr,
                    start_new_session=True,
                )
                with self._process_lock:
                    self._active_process = process
                    if self._cancel_requested:
                        terminate_owned_process_tree(process)
                interrupted = False
                timed_out = False
                reap_failed = False
                try:
                    while process.poll() is None:
                        with self._process_lock:
                            cancelled = self._cancel_requested
                        if cancelled:
                            interrupted = True
                            break
                        now = time.monotonic()
                        if deadline is not None and now >= deadline:
                            interrupted = True
                            break
                        remaining = effective_deadline - now
                        if remaining <= 0:
                            timed_out = True
                            break
                        try:
                            process.wait(timeout=min(0.05, max(0.001, remaining)))
                        except subprocess.TimeoutExpired:
                            pass
                    with self._process_lock:
                        if self._cancel_requested:
                            interrupted = True
                    if interrupted or timed_out:
                        terminate_owned_process_tree(process)
                        reap_failed = True
                        await_owned_process_exit(process)
                        reap_failed = False
                        return None, "TimeoutExpired", interrupted
                    stdout.seek(0)
                    out_text = stdout.read(4096).decode("utf-8", "replace")
                    stderr.seek(0)
                    err_text = stderr.read(4096).decode("utf-8", "replace")
                    candidate = (out_text or err_text).strip()[:200]
                    if process.returncode == 0 and candidate:
                        return candidate, None, False
                    return None, f"exit {process.returncode}", False
                finally:
                    try:
                        if not reap_failed:
                            terminate_owned_process_tree(process)
                            await_owned_process_exit(process)
                    finally:
                        with self._process_lock:
                            if self._active_process is process:
                                self._active_process = None
        except OSError as exc:
            return None, type(exc).__name__, False

    def _resolve_identity(
        self,
        *,
        refresh: bool = False,
        deadline: float | None = None,
    ) -> tuple[dict[str, Any] | None, bool]:
        if not refresh and hasattr(self, "_implementation_identity"):
            return dict(self._implementation_identity), False
        binary = (
            _resolve_binary(self.config.get("binary"))
            if refresh
            else getattr(self, "_resolved_binary", None)
            or _resolve_binary(self.config.get("binary"))
        )
        if not binary:
            raise ValueError(self.name + ": executable is unavailable")
        self._resolved_binary = binary
        with self._process_lock:
            if self._cancel_requested:
                return None, True
        if deadline is not None and time.monotonic() >= deadline:
            return None, True
        with open(binary, "rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        reported, probe_error, interrupted = self._probe_version(
            binary, deadline=deadline
        )
        if interrupted:
            return None, True
        identity = {
            "identity_source": "executable bytes observed outside the timed calls",
            "engine": str(self.config.get("engine") or "diting"),
            "deployment": "local process",
            "binary_sha256": digest,
            "reported_version": reported,
            "version_probe_error": probe_error,
        }
        self._implementation_identity = identity
        return dict(identity), False

    def implementation_identity(self, *, refresh: bool = False) -> dict[str, Any]:
        """Snapshot the Diting binary without exposing host paths."""
        identity, _ = self._resolve_identity(refresh=refresh, deadline=None)
        if identity is None:
            raise TimeoutError(self.name + ": identity probe cancelled")
        return identity

    def fetch(self, case: EvalCase, timeout: float) -> ProviderResult:
        validate_http_url(case.url)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        deadline = time.monotonic() + timeout
        binary = getattr(self, "_resolved_binary", None) or _resolve_binary(
            self.config.get("binary")
        )
        errors = self._configuration_errors(binary)
        if errors:
            return ProviderResult(
                False,
                "",
                error_type="configuration",
                error_message="; ".join(errors),
            )
        assert binary is not None
        render_tier = str(self.config.get("render_tier", "browser"))
        output_format = str(self.config.get("format", "markdown"))
        network_policy = str(self.config.get("network_policy", "unrestricted"))
        dns_mode = str(self.config.get("dns_mode", "system"))
        limit = int(self.config.get("max_bytes", 20_000_000))
        http_proxy = self.config.get("http_proxy")

        identity, interrupted = self._resolve_identity(deadline=deadline)
        remaining_budget = deadline - time.monotonic()
        if interrupted or identity is None or remaining_budget <= 0:
            return ProviderResult(
                False,
                "",
                error_type="timeout",
                error_message="Diting fetch timed out",
                metadata={
                    "engine": str(self.config.get("engine") or "diting"),
                    "extractor": (
                        "diting_native_markdown"
                        if output_format == "markdown"
                        else f"diting_native_{output_format}"
                    ),
                    "output_contract": output_format,
                    "render_tier": render_tier,
                    "wait_until": self.config.get("wait_until") or "default",
                    "dns_mode": dns_mode,
                    "session": "fresh per call",
                    "network_policy": network_policy,
                    "deployment": "local process",
                    "upstream_status": None,
                    "api_http_status": None,
                },
            )
        timeout_ms = max(1, int(inner_timeout_budget(remaining_budget) * 1000))

        fetch_args: dict[str, Any] = {
            "url": case.url,
            "format": output_format,
            "render_tier": render_tier,
            "max_chars": int(self.config.get("max_chars", 0)),
            "timeout_ms": timeout_ms,
            "auto_bypass_challenge": bool(
                self.config.get("auto_bypass_challenge", False)
            ),
        }
        if self.config.get("wait_until") is not None:
            fetch_args["wait_until"] = str(self.config["wait_until"])
        if self.config.get("full_document"):
            fetch_args["full_document"] = True
        if "sanitize" in self.config and self.config["sanitize"] is not None:
            fetch_args["sanitize"] = bool(self.config["sanitize"])
        if http_proxy:
            fetch_args["use_proxy"] = True

        metadata: dict[str, Any] = {
            "engine": identity["engine"],
            "extractor": (
                "diting_native_markdown"
                if output_format == "markdown"
                else f"diting_native_{output_format}"
            ),
            "output_contract": output_format,
            "render_tier": render_tier,
            "wait_until": self.config.get("wait_until") or "default",
            "dns_mode": dns_mode,
            "session": "fresh per call",
            "network_policy": network_policy,
            "deployment": "local process",
            "binary_sha256": identity["binary_sha256"],
            "upstream_status": None,
            "api_http_status": None,
        }
        if identity.get("reported_version"):
            metadata["reported_version"] = identity["reported_version"]
            metadata["browser_version"] = identity["reported_version"]
        if identity.get("version_probe_error"):
            metadata["browser_version_probe_error"] = identity["version_probe_error"]

        command = [binary, "mcp"]
        if self.config.get("allow_private_network"):
            command.append("--allow-private-network")
        if network_policy == "loopback_only":
            command = [*sandbox_exec_command(LOOPBACK_SANDBOX_PROFILE), *command]

        rpc_payload = (
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": _MCP_PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "webstone", "version": "1"},
                    },
                },
                ensure_ascii=False,
            )
            + "\n"
            + json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "diting_fetch", "arguments": fetch_args},
                },
                ensure_ascii=False,
            )
            + "\n"
        ).encode("utf-8")

        with tempfile.TemporaryDirectory(prefix="webstone-diting-") as data_dir:
            base_env = {
                key: value
                for key, value in os.environ.items()
                if key not in _STRIPPED_ENV_VARS
            }
            base_env.update({
                "DITING_DATA_DIR": data_dir,
                "DITING_NO_PLUGINS": "1",
                "DITING_STORE": "0",
                "DITING_EPHEMERAL": "1",
                "DITING_DISABLE_CDP": "1",
            })
            if self.config.get("ca_cert"):
                base_env["SSL_CERT_FILE"] = str(self.config["ca_cert"])
            if http_proxy:
                base_env["DITING_PROXY"] = str(http_proxy)
                base_env["DITING_PROXY_MODE"] = "all"

            with native_process_dns_environment(
                dns_mode,
                self.config.get("native_dns_library"),
                deadline,
                metadata,
                base_env,
            ) as process_env:
                raw, diagnostic, stopped, returncode, stdout_bytes, stderr_bytes = (
                    self._run_mcp_process(
                        command,
                        rpc_payload,
                        process_env or base_env,
                        deadline,
                        limit,
                    )
                )

        metadata.update(
            exit_code=returncode,
            stderr=diagnostic,
            stdout_bytes=stdout_bytes,
            stdout_truncated=stdout_bytes > limit,
            stderr_bytes=stderr_bytes,
            stderr_truncated=stderr_bytes > limit,
        )

        if stopped or len(raw) > limit or stderr_bytes > limit:
            error_type = stopped or "output_too_large"
            message = (
                "Diting fetch timed out"
                if error_type == "timeout"
                else "Diting output exceeded max_bytes"
            )
            return ProviderResult(
                False,
                "",
                error_type=error_type,
                error_message=message,
                metadata=metadata,
            )

        response = _extract_response_message(raw, request_id=2)
        if response is None:
            detail = diagnostic.strip()[:1000]
            return ProviderResult(
                False,
                "",
                error_type="worker_error",
                error_message=detail
                or f"Diting exited with code {returncode} without a tool response",
                metadata=metadata,
            )

        if isinstance(response.get("error"), dict):
            rpc_err = response["error"]
            return ProviderResult(
                False,
                "",
                error_type="tool_error",
                error_message=str(rpc_err.get("message") or "MCP RPC error"),
                metadata=metadata,
            )

        tool_result = response.get("result")
        if not isinstance(tool_result, dict):
            return ProviderResult(
                False,
                "",
                error_type="worker_error",
                error_message="Invalid MCP tool result envelope",
                metadata=metadata,
            )

        tool_text = _extract_tool_text(tool_result)
        if tool_result.get("isError"):
            error_type, error_message, api_status = _parse_mcp_tool_error(
                tool_text or ""
            )
            metadata["api_http_status"] = api_status
            return ProviderResult(
                False,
                "",
                error_type=error_type,
                error_message=error_message,
                metadata=metadata,
            )

        if tool_text is None:
            return ProviderResult(
                False,
                "",
                error_type="worker_error",
                error_message="Diting MCP response omitted text content",
                metadata=metadata,
            )

        try:
            payload = json.loads(tool_text)
        except ValueError:
            return ProviderResult(
                False,
                "",
                error_type="worker_error",
                error_message="Diting returned non-JSON tool payload",
                metadata=metadata,
            )

        if not isinstance(payload, dict) or not isinstance(payload.get("content"), str):
            return ProviderResult(
                False,
                "",
                error_type="worker_error",
                error_message="Diting response omitted string content field",
                metadata=metadata,
            )

        content = payload["content"]
        upstream_status = payload.get("status")
        if not _is_int(upstream_status):
            upstream_status = None
        final_url = (
            payload["url"]
            if isinstance(payload.get("url"), str) and payload["url"]
            else case.url
        )
        title = payload.get("title") if isinstance(payload.get("title"), str) else None
        metadata["upstream_status"] = upstream_status
        metadata["truncated"] = bool(payload.get("truncated", False))
        if isinstance(payload.get("tier"), str):
            metadata["observed_tier"] = payload["tier"]
        if isinstance(payload.get("document_language"), str):
            metadata["document_language"] = payload["document_language"]
        if isinstance(payload.get("redirected_from"), list):
            metadata["redirected_from"] = payload["redirected_from"]

        if upstream_status is not None and not (200 <= upstream_status < 300):
            return ProviderResult(
                False,
                content,
                status_code=upstream_status,
                final_url=final_url,
                title=title,
                error_type="http_error",
                error_message=f"Diting fetched HTTP {upstream_status}",
                metadata=metadata,
            )

        return ProviderResult(
            True,
            content,
            status_code=upstream_status,
            final_url=final_url,
            title=title,
            metadata=metadata,
        )

    def _run_mcp_process(
        self,
        command: list[str],
        payload: bytes,
        env: dict[str, str],
        deadline: float,
        limit: int,
    ) -> tuple[bytes, str, str | None, int | None, int, int]:
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            with self._process_lock:
                if self._cancel_requested:
                    raise TimeoutError("Diting fetch cancelled before launch")
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=stdout,
                stderr=stderr,
                env=env,
                start_new_session=True,
            )
            with self._process_lock:
                self._active_process = process
                if self._cancel_requested:
                    terminate_owned_process_tree(process)
            stopped: str | None = None
            reap_failed = False
            try:
                assert process.stdin is not None
                stdin_pipe = process.stdin
                view = memoryview(payload)
                written = 0
                with selectors.DefaultSelector() as selector:
                    if not view:
                        try:
                            stdin_pipe.close()
                        except (BrokenPipeError, OSError):
                            pass
                        stdin_pipe = None
                    else:
                        os.set_blocking(stdin_pipe.fileno(), False)
                        selector.register(stdin_pipe.fileno(), selectors.EVENT_WRITE)

                    while process.poll() is None:
                        with self._process_lock:
                            cancelled = self._cancel_requested
                        if cancelled:
                            stopped = "timeout"
                            break
                        if (
                            os.fstat(stdout.fileno()).st_size > limit
                            or os.fstat(stderr.fileno()).st_size > limit
                        ):
                            stopped = "output_too_large"
                            break
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            stopped = "timeout"
                            break
                        slice_timeout = min(0.05, max(0.001, remaining))
                        if stdin_pipe is not None:
                            events = selector.select(timeout=slice_timeout)
                            if events:
                                try:
                                    n = os.write(stdin_pipe.fileno(), view[written:])
                                except BlockingIOError:
                                    n = 0
                                except (BrokenPipeError, OSError):
                                    selector.unregister(stdin_pipe.fileno())
                                    try:
                                        stdin_pipe.close()
                                    except (BrokenPipeError, OSError):
                                        pass
                                    stdin_pipe = None
                                else:
                                    written += n
                                    if written >= len(view):
                                        selector.unregister(stdin_pipe.fileno())
                                        try:
                                            stdin_pipe.close()
                                        except (BrokenPipeError, OSError):
                                            pass
                                        stdin_pipe = None
                        else:
                            try:
                                process.wait(timeout=slice_timeout)
                            except subprocess.TimeoutExpired:
                                pass
                with self._process_lock:
                    if self._cancel_requested:
                        stopped = "timeout"
                if stopped:
                    terminate_owned_process_tree(process)
                    reap_failed = True
                    await_owned_process_exit(process)
                    reap_failed = False
                stdout_bytes = os.fstat(stdout.fileno()).st_size
                stderr_bytes = os.fstat(stderr.fileno()).st_size
                if stopped is None and (stdout_bytes > limit or stderr_bytes > limit):
                    stopped = "output_too_large"
                stdout.seek(0)
                raw = stdout.read(limit + 1)
                stderr.seek(0)
                diagnostic_raw = stderr.read(limit + 1)
                diagnostic = diagnostic_raw[:limit].decode("utf-8", "replace")
            finally:
                try:
                    if not reap_failed:
                        terminate_owned_process_tree(process)
                        await_owned_process_exit(process)
                finally:
                    if process.stdin is not None and not process.stdin.closed:
                        try:
                            process.stdin.close()
                        except (BrokenPipeError, OSError):
                            pass
                    with self._process_lock:
                        if self._active_process is process:
                            self._active_process = None
        return raw, diagnostic, stopped, process.returncode, stdout_bytes, stderr_bytes
