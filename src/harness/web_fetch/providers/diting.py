"""One-shot Diting native fetches and file downloads over stdio MCP."""

from __future__ import annotations

import base64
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
from harness.record_io import canonical_json_sha256
from harness.web_fetch.models import ProviderResult
from harness.web_fetch.native_projection import native_answer_projection
from harness.web_fetch.native_routes import NativeRoute, checked_url_slot
from harness.web_fetch.network_dns import (
    native_process_dns_environment,
    validate_dns_mode,
    validate_native_dns_library,
)
from harness.web_fetch.native_routes import request_locale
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
_ANSWER_FORMAT_MAP = {
    "html": "html",
    "text": "plain_text",
    "markdown": "markdown",
    "citations": "markdown",
}
_WAIT_UNTIL_VALUES = frozenset({
    "domcontentloaded",
    "load",
    "networkidle",
    "domstable",
    "done",
})
_CATEGORIES = frozenset({
    "web",
    "dynamic",
    "risk_control",
    "document",
    "web_media",
    "media_file",
    "challenge",
    "articles",
})
_CATEGORY_FETCH_KEYS = frozenset({
    "format",
    "render_tier",
    "wait_until",
    "wait_ms",
    "wait_secs",
    "layout",
    "disable_css",
    "viewport",
    "full_document",
    "sanitize",
    "max_chars",
    "timeout_ms",
})
_NETWORK_POLICIES = frozenset({"unrestricted", "loopback_only"})
_HTTP_ERROR_PREFIX = re.compile(r"^HTTP\s+(\d{3}):\s*(.*)$", re.DOTALL)
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_ERROR_KIND_MAP = {
    "timeout": "timeout",
    "network": "network",
    "rate_limited": "rate_limit",
}
_STRIPPED_ENV_VARS = frozenset({
    "DITING_BIND",
    "DITING_DOWNLOAD_DIR",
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


def _is_valid_viewport(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == {"width", "height"}
        and _is_int(value["width"])
        and _is_int(value["height"])
        and 1 <= value["width"] <= 8192
        and 1 <= value["height"] <= 32768
    )


def _validate_fetch_options(options: dict[str, Any], *, prefix: str = "") -> list[str]:
    errors: list[str] = []
    if "render_tier" in options and (
        not isinstance(options["render_tier"], str)
        or options["render_tier"] not in _RENDER_TIERS
    ):
        errors.append(f"{prefix}render_tier")
    if "format" in options and (
        not isinstance(options["format"], str)
        or options["format"] not in _OUTPUT_FORMATS
    ):
        errors.append(f"{prefix}format")
    if (
        "wait_until" in options
        and options["wait_until"] is not None
        and (
            not isinstance(options["wait_until"], str)
            or options["wait_until"] not in _WAIT_UNTIL_VALUES
        )
    ):
        errors.append(f"{prefix}wait_until")
    if "wait_ms" in options and options["wait_ms"] is not None:
        val = options["wait_ms"]
        if not _is_int(val) or not (0 <= val <= 60_000):
            errors.append(f"{prefix}wait_ms")
    if "wait_secs" in options and options["wait_secs"] is not None:
        val = options["wait_secs"]
        if not _is_int(val) or not (0 <= val <= 60):
            errors.append(f"{prefix}wait_secs")
    if (
        options.get("wait_ms") is not None
        and options.get("wait_secs") is not None
    ):
        errors.append(f"{prefix}wait_ms/wait_secs are mutually exclusive")
    if "timeout_ms" in options and options["timeout_ms"] is not None:
        val = options["timeout_ms"]
        if not _is_int(val) or val <= 0:
            errors.append(f"{prefix}timeout_ms")
    if "max_chars" in options:
        val = options["max_chars"]
        if not _is_int(val) or val < 0:
            errors.append(f"{prefix}max_chars")
    for flag in ("layout", "disable_css", "full_document"):
        if flag in options and not isinstance(options[flag], bool):
            errors.append(f"{prefix}{flag}")
    if (
        "sanitize" in options
        and options["sanitize"] is not None
        and not isinstance(options["sanitize"], bool)
    ):
        errors.append(f"{prefix}sanitize")
    if "viewport" in options and options["viewport"] is not None:
        if not _is_valid_viewport(options["viewport"]):
            errors.append(f"{prefix}viewport")
    return errors


def _read_contained_download(
    data_dir: str, raw_path: str, limit: int
) -> tuple[bytes | None, str | None, str | None]:
    """Read a downloaded file strictly inside `data_dir` without symlink escape."""
    if not raw_path or any(ord(char) < 32 for char in raw_path):
        return None, "worker_error", "Diting download returned an invalid path"
    raw_root = Path(data_dir)
    root = raw_root.resolve()
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        return None, "worker_error", "Diting download returned a non-absolute path"
    rel: Path | None = None
    for prefix in (root, raw_root):
        try:
            rel = candidate.relative_to(prefix)
            break
        except ValueError:
            continue
    if rel is None or rel == Path(".") or ".." in rel.parts:
        return None, "worker_error", "Diting download path escaped temporary download directory"
    # Inspect the original un-resolved components below the download root so
    # intermediate directory symlinks (even targeting inside `root`) are rejected.
    cursor = root
    for part in rel.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            return None, "worker_error", "Diting download path traversed a symlink"
    try:
        resolved = cursor.resolve(strict=True)
    except OSError:
        return None, "worker_error", "Diting download file is missing"
    if not resolved.is_relative_to(root) or resolved == root or not resolved.is_file():
        return None, "worker_error", "Diting download path is not a regular file"
    size = resolved.stat().st_size
    if size > limit:
        return None, "output_too_large", "Diting download exceeded max_bytes"
    return resolved.read_bytes(), None, None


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
    # MCP stdio framing is strictly LF-delimited; never use str.splitlines(),
    # which splits JSON strings containing Unicode U+2028/U+2029 or VT/FF.
    for chunk in raw.split(b"\n"):
        stripped = chunk.strip()
        if not stripped:
            continue
        try:
            message = json.loads(stripped.decode("utf-8", "replace"))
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
    """Run one-shot Diting native fetches and file downloads over stdio MCP."""

    capability_flags = frozenset({"local_network"})

    native_configuration_fields = (
        *Provider.native_configuration_fields,
        "render_tier",
        "format",
        "wait_ms",
        "wait_secs",
        "layout",
        "disable_css",
        "viewport",
        "full_document",
        "sanitize",
        "max_chars",
        "auto_bypass_challenge",
        "category_options",
        "parameter_profile",
        "parameter_profile_sha256",
    )

    @classmethod
    def launches_local_browser(cls, config: dict[str, Any]) -> bool:
        return True

    @staticmethod
    def native_category(case: EvalCase) -> str:
        if case.task_kind == "file":
            return "media_file"
        return "web_media" if case.track in {"image", "video"} else case.track

    @staticmethod
    def native_answer_selection(selection):
        """Pre-call answer selection; part of the frozen policy identity."""
        interface = selection.interface
        if selection.task_kind == "file" or interface in {
            "mcp_diting_download",
            "original_file_bytes",
        }:
            return {
                "schema_version": 2,
                "source_format": "bytes",
                "content_format": "empty",
                "files": {"format": "raw_bytes"},
            }
        payload = selection.payload
        if interface in {"html", "mcp_diting_fetch_html"}:
            answer_format = "html"
        elif interface in {"text", "mcp_diting_fetch_text"}:
            answer_format = "plain_text"
        else:
            answer_format = "markdown"
        return {
            "schema_version": 2,
            "content_pointer": ["content"],
            "content_format": "text" if isinstance(payload.get("content"), str) else "empty",
            "answer_format": answer_format,
            "result_fields": {
                "title": {"pointer": ["title"], "format": "text_or_none"},
                "final_url": {
                    "pointer": ["url"],
                    "format": "text_or_none",
                    "nonempty": True,
                    "fallback": "request_url",
                },
            },
        }

    def _effective_fetch_options(self, case: EvalCase) -> dict[str, Any]:
        merged: dict[str, Any] = {
            "format": self.config.get("format", "markdown"),
            "render_tier": self.config.get("render_tier", "browser"),
            "max_chars": self.config.get("max_chars", 0),
        }
        for key in (
            "wait_until",
            "wait_ms",
            "wait_secs",
            "layout",
            "disable_css",
            "viewport",
            "full_document",
            "sanitize",
            "timeout_ms",
        ):
            if key in self.config and self.config[key] is not None:
                merged[key] = self.config[key]
        if self._native_mode:
            categories = self.config.get("category_options")
            if isinstance(categories, dict):
                override = categories.get(self.native_category(case))
                if isinstance(override, dict):
                    if "wait_ms" in override:
                        merged.pop("wait_secs", None)
                    elif "wait_secs" in override:
                        merged.pop("wait_ms", None)
                    merged.update(override)
        return merged

    def native_route(self, case: EvalCase) -> NativeRoute:
        if case.task_kind == "file":
            return NativeRoute("jsonl", "mcp_diting_download", ("original_bytes",))
        output_format = str(self._effective_fetch_options(case).get("format", "markdown"))
        return NativeRoute(
            "jsonl",
            f"mcp_diting_fetch_{output_format}",
            ("content", "title", "url"),
        )

    def _mcp_tool_request(
        self,
        case: EvalCase,
        timeout: float,
        *,
        remaining_budget: float | None = None,
    ) -> tuple[str, dict[str, Any]]:
        http_proxy = self.config.get("http_proxy")
        if case.task_kind == "file":
            dl_args: dict[str, Any] = {"url": case.url}
            if http_proxy:
                dl_args["use_proxy"] = True
            return "diting_download", dl_args

        opts = self._effective_fetch_options(case)
        if self._native_mode:
            ceiling_ms = max(1, int(timeout * 1000))
            if opts.get("timeout_ms") is not None:
                timeout_ms = min(int(opts["timeout_ms"]), ceiling_ms)
            else:
                timeout_ms = max(1, int(inner_timeout_budget(timeout, native_default=False) * 1000))
        else:
            budget = remaining_budget if remaining_budget is not None else timeout
            if opts.get("timeout_ms") is not None:
                timeout_ms = min(int(opts["timeout_ms"]), max(1, int(budget * 1000)))
            else:
                timeout_ms = max(1, int(inner_timeout_budget(budget) * 1000))

        fetch_args: dict[str, Any] = {
            "url": case.url,
            "format": str(opts.get("format", "markdown")),
            "render_tier": str(opts.get("render_tier", "browser")),
            "max_chars": int(opts.get("max_chars", 0)),
            "timeout_ms": timeout_ms,
            "auto_bypass_challenge": bool(
                self.config.get("auto_bypass_challenge", False)
            ),
        }
        if opts.get("wait_until") is not None:
            fetch_args["wait_until"] = str(opts["wait_until"])
        if opts.get("wait_ms") is not None:
            fetch_args["wait_ms"] = int(opts["wait_ms"])
        elif opts.get("wait_secs") is not None:
            fetch_args["wait_secs"] = int(opts["wait_secs"])
        if opts.get("layout"):
            fetch_args["layout"] = True
        if opts.get("disable_css"):
            fetch_args["disable_css"] = True
        if opts.get("viewport") is not None:
            fetch_args["viewport"] = {
                "width": int(opts["viewport"]["width"]),
                "height": int(opts["viewport"]["height"]),
            }
        if opts.get("full_document"):
            fetch_args["full_document"] = True
        if opts.get("sanitize") is not None:
            fetch_args["sanitize"] = bool(opts["sanitize"])
        if http_proxy:
            fetch_args["use_proxy"] = True
        return "diting_fetch", fetch_args

    def native_worker_request(
        self,
        case: EvalCase,
        timeout: float,
        diagnostic_path: str | None = None,
    ) -> dict[str, Any]:
        del diagnostic_path
        tool_name, args = self._mcp_tool_request(case, timeout)
        return self._request_record(case, tool_name, args)

    @staticmethod
    def _request_record(case, tool_name, args):
        normalized_args = {**args, "url": checked_url_slot(case, args.get("url"))}
        return {
            "tool": tool_name,
            "url": case.url,
            "arguments": normalized_args,
        }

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
        from harness.web_fetch.method_profiles import profile_configuration_errors

        errors: list[str] = profile_configuration_errors(self.type, self.config)
        try:
            dns_mode = validate_dns_mode(self.config.get("dns_mode", "system"))
            if dns_mode == "public_doh":
                validate_native_dns_library(self.config.get("native_dns_library"))
        except ValueError as error:
            errors.append(str(error))
        network_policy = self.config.get("network_policy", "unrestricted")
        if not isinstance(network_policy, str) or network_policy not in _NETWORK_POLICIES:
            errors.append("network_policy")
        elif (
            network_policy == "loopback_only"
            and not sandbox_exec_available()
        ):
            errors.append("macos sandbox-exec for loopback_only network policy")
        errors.extend(_validate_fetch_options(self.config))
        max_bytes = self.config.get("max_bytes", 20_000_000)
        if not _is_int(max_bytes) or max_bytes <= 0:
            errors.append("max_bytes")
        for flag in (
            "allow_private_network",
            "auto_bypass_challenge",
            "uniform_native_parameters",
        ):
            if flag in self.config and not isinstance(self.config[flag], bool):
                errors.append(flag)
        if self._native_mode and self.config.get("auto_bypass_challenge") is True:
            errors.append("auto_bypass_challenge cannot be enabled in uniform native mode")
        expected_sha256 = self.config.get("expected_binary_sha256")
        if expected_sha256 is not None and (
            not isinstance(expected_sha256, str)
            or _SHA256_HEX.fullmatch(expected_sha256) is None
        ):
            errors.append("expected_binary_sha256")
        categories = self.config.get("category_options")
        if categories is not None:
            if not isinstance(categories, dict) or set(categories) - _CATEGORIES:
                errors.append("category_options")
            else:
                if categories and not self._native_mode:
                    errors.append("category_options requires uniform_native_parameters")
                for category, options in categories.items():
                    if not isinstance(options, dict):
                        errors.append(f"category_options.{category}")
                        continue
                    allowed = set() if category == "media_file" else _CATEGORY_FETCH_KEYS
                    unknown = sorted(str(k) for k in set(options) - allowed)
                    if unknown:
                        errors.append(
                            f"category_options.{category} unsupported keys: {', '.join(unknown)}"
                        )
                    else:
                        errors.extend(
                            _validate_fetch_options(
                                options, prefix=f"category_options.{category}."
                            )
                        )
        if not binary:
            errors.append("binary (set DITING_BINARY or install diting on PATH)")
        return errors

    def validate(self) -> list[str]:
        if hasattr(self, "_implementation_identity"):
            del self._implementation_identity
        binary = _resolve_binary(self.config.get("binary"))
        self._resolved_binary = binary
        errors = self._configuration_errors(binary)
        if not errors and (
            self.config.get("expected_version") is not None
            or self.config.get("expected_binary_sha256") is not None
        ):
            identity = self.implementation_identity(refresh=True)
            if self.config.get("expected_version") is not None:
                try:
                    require_expected_provider_versions(
                        {self.name: identity},
                        {self.name: self.config},
                    )
                except ValueError as error:
                    errors.append(str(error))
            expected_sha256 = self.config.get("expected_binary_sha256")
            if expected_sha256 is not None and identity.get("binary_sha256") != expected_sha256:
                errors.append(f"Diting binary SHA-256 {expected_sha256}")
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

    def fetch(
        self,
        case: EvalCase,
        timeout: float,
        *,
        native_route_ledger=None,
    ) -> ProviderResult:
        validate_http_url(case.url)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        self.check_native_call(case)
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
        is_file_task = case.task_kind == "file"
        opts = {} if is_file_task else self._effective_fetch_options(case)
        render_tier = str(opts.get("render_tier", "browser"))
        output_format = str(opts.get("format", "markdown"))
        network_policy = str(self.config.get("network_policy", "unrestricted"))
        dns_mode = str(self.config.get("dns_mode", "system"))
        limit = int(self.config.get("max_bytes", 20_000_000))
        http_proxy = self.config.get("http_proxy")

        locale = request_locale(case)
        base_metadata: dict[str, Any] = {
            **({"request_locale": locale, "locale_control": "browser_default"} if locale else {}),
            "engine": str(self.config.get("engine") or "diting"),
            "extractor": (
                "diting_native_download"
                if is_file_task
                else (
                    "diting_native_markdown"
                    if output_format == "markdown"
                    else f"diting_native_{output_format}"
                )
            ),
            "output_contract": "original_file_bytes" if is_file_task else output_format,
            "render_tier": "download" if is_file_task else render_tier,
            "wait_until": "default" if is_file_task else (opts.get("wait_until") or "default"),
            "dns_mode": dns_mode,
            "session": "fresh per call",
            "network_policy": network_policy,
            "deployment": "local process",
            "upstream_status": None,
            "api_http_status": None,
        }
        if not is_file_task:
            base_metadata["answer_format"] = _ANSWER_FORMAT_MAP.get(output_format, "markdown")

        identity, interrupted = self._resolve_identity(deadline=deadline)
        remaining_budget = deadline - time.monotonic()
        if interrupted or identity is None or remaining_budget <= 0:
            return ProviderResult(
                False,
                "",
                error_type="timeout",
                error_message="Diting fetch timed out",
                metadata=base_metadata,
            )

        tool_name, tool_args = self._mcp_tool_request(
            case, timeout, remaining_budget=remaining_budget
        )

        metadata: dict[str, Any] = {
            **base_metadata,
            "engine": identity["engine"],
            "binary_sha256": identity["binary_sha256"],
        }
        if identity.get("reported_version"):
            metadata["reported_version"] = identity["reported_version"]
            metadata["browser_version"] = identity["reported_version"]
        if identity.get("version_probe_error"):
            metadata["browser_version_probe_error"] = identity["version_probe_error"]

        if native_route_ledger is not None:
            route = self.native_route(case)
            normalized_request = self._request_record(case, tool_name, tool_args)
            normalized_request["url"] = "<input-url>"
            self.capture_native_request(
                case,
                native_route_ledger=native_route_ledger,
                transport=route.transport,
                interface=route.interface,
                parameters={
                    "request": normalized_request,
                    "command_sha256": canonical_json_sha256([]),
                },
            )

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
                    "params": {"name": tool_name, "arguments": tool_args},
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
                "DITING_DOWNLOAD_DIR": data_dir,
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

            if is_file_task:
                if not isinstance(payload, dict) or not isinstance(payload.get("path"), str):
                    return ProviderResult(
                        False,
                        "",
                        error_type="worker_error",
                        error_message="Diting download response omitted string path field",
                        metadata=metadata,
                    )
                file_bytes, err_type, err_msg = _read_contained_download(
                    data_dir, payload["path"], limit
                )
                if err_type is not None or file_bytes is None:
                    return ProviderResult(
                        False,
                        "",
                        error_type=err_type or "worker_error",
                        error_message=err_msg or "Failed to read downloaded file",
                        metadata=metadata,
                    )
                metadata["upstream_status"] = 200
                if isinstance(payload.get("content_type"), str):
                    metadata["content_type"] = payload["content_type"]
                metadata["downloaded_bytes"] = len(file_bytes)
                if self._native_mode:
                    metadata["_raw_stdout_b64"] = base64.b64encode(file_bytes).decode("ascii")
                    metadata["raw_stdout_sha256"] = hashlib.sha256(file_bytes).hexdigest()
                    metadata["raw_stdout_bytes"] = len(file_bytes)
                    metadata["native_answer_projection"] = native_answer_projection(
                        "diting",
                        case,
                        {},
                        200,
                        interface="original_file_bytes",
                    )
                return ProviderResult(
                    True,
                    "",
                    files=[{"data": file_bytes}] if file_bytes else [],
                    status_code=200,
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

        if self._native_mode:
            raw_payload = tool_text.encode("utf-8")
            metadata["_raw_response_b64"] = base64.b64encode(raw_payload).decode("ascii")
            metadata["raw_response_sha256"] = hashlib.sha256(raw_payload).hexdigest()
            metadata["raw_response_bytes"] = len(raw_payload)
            metadata["native_answer_projection"] = native_answer_projection(
                "diting",
                case,
                payload,
                upstream_status,
                interface=output_format,
            )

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
