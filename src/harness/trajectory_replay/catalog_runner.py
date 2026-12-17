"""Replay one frozen WebArena catalog in its declared task order.

The catalog runs through the shared replay loop (``core.runner.replay_attempts``)
on one of two execution backends: a local browser process or a hosted CDP browser.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import os
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from urllib.parse import urlsplit

from harness.env_file import local_setting, parse_env_file, select_env_file
from harness.environments.browser import (
    BROWSERS,
    HOST_RESOLVER_RULES,
    REQUEST_BRIDGE,
    BrowserAdapter,
    reference_engine,
)
from harness.environments.webarena.topology import (
    TRUSTED_RECORDED_HOSTS,
    require_site_credentials,
)
from harness.process_ownership import bind_parent_lifetime
from harness.record_io import file_sha256
from harness.reporting.versions import collection_identity
from harness.safety import unlinked_path
from harness.trajectory_replay.catalog_contracts import (
    RUN_SCHEMA,
    apply_action_overrides,
    catalog_action_overrides,
    completed_task_ids,
    load_catalog_inputs,
    repository_root,
    row_source_sites,
    validate_environment_preparation,
    verify_physical_evidence,
)
from harness.trajectory_replay.core.runner import replay_attempts
from harness.trajectory_replay.remote_execution import (
    finalize_interrupted_task,
    run_replay_task,
    sanitize_remote_text,
    start_local_browser,
    stop_browser,
)
from harness.trajectory_replay.remote_runtime import (
    load_remote_sites,
    rebind_remote_calls,
    remote_benchmark,
)
from harness.trajectory_replay.runtime_deadline import (
    RuntimeDeadlineExceeded,
    check_deadline,
    deadline_path,
)
from harness.trajectory_replay.webarena_corrections import (
    catalog_corrections,
    load_corrections,
)
from harness.trajectory_replay.webarena_runtime_source import verify_webarena_runtime_source


def _append(path: Path, row: dict) -> None:
    with path.open("a", encoding="utf-8") as target:
        target.write(json.dumps(row, ensure_ascii=False) + "\n")
        target.flush()
        os.fsync(target.fileno())


def _task_ids(
    declared: list[int],
    task_from: int | None,
    task_to: int | None,
    selected: list[int] | None = None,
) -> list[int]:
    if not declared or len(set(declared)) != len(declared):
        raise ValueError("catalog task order is empty or contains duplicates")
    if selected:
        if task_from is not None or task_to is not None:
            raise ValueError("explicit task IDs cannot be combined with a task range")
        if len(set(selected)) != len(selected) or any(
            task_id not in declared for task_id in selected
        ):
            raise ValueError("explicit task IDs must be unique catalog members")
        expected = [task_id for task_id in declared if task_id in set(selected)]
        if selected != expected:
            raise ValueError("explicit task IDs must follow catalog order")
        return selected
    lower = declared[0] if task_from is None else task_from
    upper = declared[-1] if task_to is None else task_to
    if lower not in declared or upper not in declared:
        raise ValueError("task range endpoints must belong to the catalog")
    start = declared.index(lower)
    end = declared.index(upper)
    if start > end:
        raise ValueError("task range is reversed in catalog order")
    return declared[start : end + 1]


def _task_origins(benchmark: object, task_id: int, sites: dict) -> set[str]:
    """Return only the fixture origins declared by the current official task.

    Browsers without ``Storage.clearDataForOrigin`` clear site storage by
    visiting each supplied origin. Passing the whole deployment makes an
    unrelated site outage invalidate every task in the cohort and does extra
    cross-site work before each replay.
    """

    task = benchmark.get_task(task_id)
    return {
        f"{urlsplit(sites[site]).scheme}://{urlsplit(sites[site]).netloc}"
        for site in task.sites
    }


def _committed_attempt(task_dir: Path, task_id: int) -> dict | None:
    result_path = task_dir / "result.json"
    if result_path.is_symlink():
        raise ValueError("Committed result must not be a symlink")
    if not result_path.is_file():
        return None
    row = json.loads(result_path.read_text(encoding="utf-8"))
    if row.get("task_id") != task_id:
        raise ValueError(f"task {task_id} committed result identity changed")
    verify_physical_evidence(task_dir.parent, row)
    return row


def _recover_completed_attempts(output: Path, progress: Path, ids: list[int]) -> set[int]:
    """Commit a finished result left between task completion and progress append."""

    done = completed_task_ids(progress, ids)
    while len(done) < len(ids):
        task_id = ids[len(done)]
        task_dir = output / f"task-{task_id}"
        if not task_dir.exists():
            break
        row = _committed_attempt(task_dir, task_id)
        if row is None:
            raise ValueError(
                f"task {task_id} has interrupted evidence without a committed result; "
                "use a fresh prepared deployment before retrying"
            )
        _append(progress, row)
        done.add(task_id)
    return done


def _load_task_selection(path: Path) -> list[int]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("task selection must be a regular file")
    payload = json.loads(path.read_text(encoding="utf-8"))
    task_ids = payload.get("task_ids") if isinstance(payload, dict) else None
    if (
        not isinstance(payload, dict)
        or payload.get("schema") != "lex_webarena_replay_selection/1"
        or not isinstance(task_ids, list)
        or not task_ids
        or any(type(task_id) is not int for task_id in task_ids)
    ):
        raise ValueError("task selection contract is invalid")
    return task_ids


def _load_env_values(path: Path) -> dict[str, str]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("credential environment file must be a regular file")
    return parse_env_file(path)


def _load_environment_profile(path: Path, engine: str, env_file: Path) -> dict:
    """Read the versioned profile and resolve its named routing variables locally."""

    profile = json.loads(path.read_text(encoding="utf-8"))
    names = profile.get("host_overrides_env")
    if names is None or not _declares(engine, HOST_RESOLVER_RULES, REQUEST_BRIDGE):
        return profile
    if (
        not isinstance(names, dict)
        or set(names) != {"pattern", "address"}
        or "host_overrides" in profile
    ):
        raise ValueError("environment host override variables are invalid")
    values = {name: local_setting(name, env_file) for name in names.values()}
    missing = [name for name, value in values.items() if not value.strip()]
    if missing:
        raise ValueError(
            f"{engine} replay on this environment requires {', '.join(sorted(missing))}"
            f" in the environment or {env_file.name}"
        )
    return {
        **profile,
        "host_overrides": [{key: values[name].strip() for key, name in names.items()}],
    }


def _declares(engine: str, *flags: str) -> bool:
    """Whether a registered engine declares any of ``flags``."""
    return engine in BROWSERS and bool(BROWSERS.get(engine).flags & set(flags))


def _hosted_cdp_config(
    path: Path, adapter: BrowserAdapter
) -> tuple[str, dict[str, str], dict[str, object]]:
    """Resolve a hosted browser's CDP endpoint from the credential file only."""
    if adapter.hosted_cdp is None:
        raise ValueError(f"{adapter.name} is not a hosted browser")
    return adapter.hosted_cdp(_load_env_values(path))


def _probe_hosted_runtime(
    adapter: BrowserAdapter,
    endpoint: str,
    headers: dict[str, str],
    *,
    timeout_ms: int = 120_000,
) -> dict[str, str]:
    """Freeze the hosted product/version identity before any task evidence exists."""

    def probe() -> dict[str, str]:
        from harness.trajectory_replay.playwright_tool import (  # noqa: PLC0415
            PlaywrightReplayTool,
        )

        tool = PlaywrightReplayTool(endpoint, engine=adapter.name, headers=headers)
        try:
            metadata = tool.runtime_metadata
            if not isinstance(metadata, dict):
                raise RuntimeError(f"{adapter.label} did not expose Browser.getVersion metadata")
            return metadata
        finally:
            tool.close()

    return _run_forked_with_watchdog(probe, timeout_ms=timeout_ms)


def _authorization_error(error: Exception) -> bool:
    return any(marker in str(error).lower() for marker in (
        "401 unauthorized", "403 forbidden", "http 401", "http 403",
        "response: 401", "response: 403",
    ))


def _recover_hosted_runtime(recovery, adapter, endpoint, headers, *, expected=None):
    metadata = None

    def verify(remaining):
        nonlocal metadata
        try:
            metadata = _probe_hosted_runtime(
                adapter, endpoint, headers, timeout_ms=max(1, int(min(30, remaining) * 1000)))
        except Exception as error:
            if _authorization_error(error):
                raise PermissionError("Hosted browser authorization failed") from None
            return False
        if expected is not None and metadata != expected:
            raise ValueError("Hosted browser identity changed after recovery")
        return True

    recovery(verify=verify)
    return metadata


def _host_resolver_rules(environment_profile: dict, engine: str) -> str | None:
    """Compile deployment-neutral host overrides into launch rules, with legacy read support."""

    if not _declares(engine, HOST_RESOLVER_RULES):
        return None
    overrides = environment_profile.get("host_overrides")
    if overrides is None:
        legacy = environment_profile.get("browser_host_resolver_rules")
        if legacy is not None and (not isinstance(legacy, str) or "\n" in legacy):
            raise ValueError("legacy Chromium host resolver rules must be one line")
        return legacy
    if not isinstance(overrides, list) or not overrides:
        raise ValueError("environment host overrides must be a nonempty list")
    rules = []
    for row in overrides:
        pattern = row.get("pattern") if isinstance(row, dict) else None
        address = row.get("address") if isinstance(row, dict) else None
        if (
            not isinstance(pattern, str)
            or not pattern
            or any(char in pattern for char in "\n,")
            or not isinstance(address, str)
            or not address
            or any(char in address for char in "\n,")
        ):
            raise ValueError("environment host override is invalid")
        rules.append(f"MAP {pattern} {address}")
    return ", ".join(rules)


def _request_bridge_options(
    environment_profile: dict,
    engine: str,
    task_origins: set[str],
    remote_binding: dict | None = None,
) -> dict[str, object]:
    """Bind a hosted browser's local bridge to the deployment's declared host routing."""

    if not _declares(engine, REQUEST_BRIDGE):
        return {
            "request_bridge_origins": None,
            "request_bridge_host_overrides": None,
        }
    return {
        "request_bridge_origins": task_origins,
        "request_bridge_host_overrides": environment_profile.get("host_overrides") or [],
        **({"request_bridge_native_fallback": True}
           if (remote_binding or {}).get("native_network_fallback") is True else {}),
    }


def _run_with_setup_recovery(
    *,
    task_id: int,
    task_dir: Path,
    process: subprocess.Popen,
    restart_browser,
    run_task,
    row: dict | None = None,
    task_timeout_ms: int | None = None,
) -> tuple[dict, subprocess.Popen]:
    """Run one task, restarting only before physical evidence exists.

    ``run_replay_task`` creates ``task_dir`` immediately before browser-session work and
    catches all later execution failures into a committed result. An exception
    with no task directory is therefore a setup failure that is safe to retry;
    once the directory exists, retrying could duplicate a physical execution.
    """

    def run_once(current: subprocess.Popen) -> dict:
        if row is None or task_timeout_ms is None:
            return run_task()
        state = {"finished": False, "timed_out": False}
        lock = threading.Lock()

        def expire() -> None:
            with lock:
                if state["finished"]:
                    return
                state["timed_out"] = True
            stop_browser(current)

        started = time.monotonic()
        deadline_path(task_dir).unlink(missing_ok=True)
        watch_done = threading.Event()

        def watch() -> None:
            while not watch_done.wait(0.02):
                try:
                    check_deadline(task_dir, started, task_timeout_ms)
                except RuntimeDeadlineExceeded as exc:
                    state["timeout_state"] = exc.state
                    expire()
                    return

        timer = threading.Thread(target=watch)
        timer.daemon = True
        timer.start()
        error: Exception | None = None
        result: dict | None = None
        try:
            result = run_task()
        except Exception as exc:
            error = exc
        finally:
            with lock:
                state["finished"] = True
                timed_out = state["timed_out"]
            watch_done.set()
            timer.join()
            deadline_path(task_dir).unlink(missing_ok=True)
        if timed_out:
            if not task_dir.is_dir():
                raise TimeoutError(
                    f"task {task_id} exceeded its {task_timeout_ms} ms budget before evidence began"
                )
            return finalize_interrupted_task(
                task_dir,
                row,
                duration_ms=int((time.monotonic() - started) * 1_000),
                task_timeout_ms=task_timeout_ms,
                timeout_state=state.get("timeout_state"),
            )
        if error is not None:
            raise error
        assert result is not None
        return result

    runtime = {"process": process}

    def execute() -> dict:
        current = runtime["process"]
        if current.poll() is not None:
            current = restart_browser(current)
            runtime["process"] = current
        return run_once(current)

    def recover() -> None:
        runtime["process"] = restart_browser(runtime["process"])

    return (
        _run_with_pre_evidence_recovery(
            task_id=task_id,
            task_dir=task_dir,
            run_once=execute,
            recover=recover,
        ),
        runtime["process"],
    )


def _run_with_pre_evidence_recovery(
    *, task_id: int, task_dir: Path, run_once, recover
) -> dict:
    """Retry once only when setup failed before any physical evidence existed."""

    try:
        return run_once()
    except (ValueError, FileExistsError, PermissionError):
        raise
    except Exception:
        first_error = traceback.format_exc()
        committed = _committed_attempt(task_dir, task_id)
        if committed is not None:
            return committed
        if task_dir.exists():
            (task_dir / ".trace.partial.json").unlink(missing_ok=True)
            return {
                "task_id": task_id,
                "status": "candidate_setup_failure",
                "error": first_error,
            }
    recover()
    try:
        return run_once()
    except (ValueError, FileExistsError, PermissionError):
        raise
    except Exception:
        committed = _committed_attempt(task_dir, task_id)
        if committed is not None:
            return committed
        if task_dir.exists():
            (task_dir / ".trace.partial.json").unlink(missing_ok=True)
        return {
            "task_id": task_id,
            "status": "candidate_setup_failure",
            "error": f"{first_error}\nsetup recovery failed:\n{traceback.format_exc()}",
        }


def _fork_worker(sender, run_task) -> None:
    bind_parent_lifetime()
    try:
        sender.send(("result", run_task()))
    except BaseException as exc:
        category = next((kind.__name__ for kind in (PermissionError, FileExistsError, ValueError)
                         if isinstance(exc, kind)), "RuntimeError")
        sender.send(("error", (category, traceback.format_exc())))
    finally:
        sender.close()


def _run_forked_with_watchdog(
    run_task, *, timeout_ms: int, task_dir: Path | None = None,
) -> dict:
    """Run one hosted-browser operation behind a killable process boundary."""

    if "fork" not in multiprocessing.get_all_start_methods():
        raise RuntimeError("hosted browser replay requires a POSIX fork process boundary")
    context = multiprocessing.get_context("fork")
    receiver, sender = context.Pipe(duplex=False)
    worker = context.Process(target=_fork_worker, args=(sender, run_task), daemon=False)
    worker.start()
    sender.close()
    try:
        started = time.monotonic()
        expired = None
        while not receiver.poll(min(0.02, timeout_ms / 1_000)):
            if task_dir is not None:
                try:
                    check_deadline(task_dir, started, timeout_ms)
                except RuntimeDeadlineExceeded as exc:
                    expired = exc
                    break
            elif time.monotonic() - started >= timeout_ms / 1_000:
                break
        else:
            expired = False
        if expired is not False:
            worker.terminate()
            worker.join(timeout=10)
            if worker.is_alive():
                worker.kill()
                worker.join(timeout=10)
            if expired is not None:
                raise expired
            raise TimeoutError(f"hosted browser operation exceeded {timeout_ms} ms")
        kind, payload = receiver.recv()
        worker.join(timeout=10)
        if worker.is_alive():
            worker.kill()
            worker.join(timeout=10)
            raise RuntimeError("hosted browser worker did not exit after returning a result")
        if kind == "error":
            category, message = payload
            error_type = {"PermissionError": PermissionError, "FileExistsError": FileExistsError,
                          "ValueError": ValueError}.get(category, RuntimeError)
            raise error_type(message)
        if worker.exitcode != 0:
            raise RuntimeError(f"hosted browser worker exited with code {worker.exitcode}")
        return payload
    finally:
        receiver.close()
        if worker.is_alive():
            worker.terminate()
            worker.join(timeout=2)
            if worker.is_alive():
                worker.kill()
                worker.join(timeout=2)


def _run_remote_with_setup_recovery(
    *,
    task_id: int,
    task_dir: Path,
    row: dict,
    task_timeout_ms: int,
    runtime_metadata: dict[str, str],
    remote_endpoint: str,
    remote_headers: dict[str, str],
    run_task,
    recover_runtime=None,
) -> dict:
    """Run a hosted task with the shared setup retry and a whole-task watchdog."""

    def run_once() -> dict:
        started = time.monotonic()
        try:
            deadline_path(task_dir).unlink(missing_ok=True)
            return _run_forked_with_watchdog(
                run_task, timeout_ms=task_timeout_ms, task_dir=task_dir,
            )
        except TimeoutError as exc:
            committed = _committed_attempt(task_dir, task_id)
            if committed is not None:
                return committed
            if not task_dir.is_dir():
                raise
            return finalize_interrupted_task(
                task_dir,
                row,
                duration_ms=int((time.monotonic() - started) * 1_000),
                task_timeout_ms=task_timeout_ms,
                timeout_state=getattr(exc, "state", None),
                runtime_metadata=runtime_metadata,
                remote_endpoint=remote_endpoint,
                remote_headers=remote_headers,
            )
        except Exception as error:
            if _authorization_error(error):
                raise PermissionError("Hosted browser authorization failed") from None
            if isinstance(error, (ValueError, FileExistsError, PermissionError)):
                raise
            committed = _committed_attempt(task_dir, task_id)
            if committed is not None:
                return committed
            if task_dir.is_dir():
                return finalize_interrupted_task(
                    task_dir, row, duration_ms=int((time.monotonic() - started) * 1000),
                    task_timeout_ms=task_timeout_ms, runtime_metadata=runtime_metadata,
                    remote_endpoint=remote_endpoint, remote_headers=remote_headers,
                    interruption_error=str(error) or type(error).__name__,
                )
            raise
        finally:
            deadline_path(task_dir).unlink(missing_ok=True)

    return _run_with_pre_evidence_recovery(
        task_id=task_id,
        task_dir=task_dir,
        run_once=run_once,
        recover=recover_runtime or (lambda: None),
    )


class LocalBrowserBackend:
    """Execution backend for a browser process started on this host.

    Each task runs behind the setup-recovery boundary and the task watchdog of
    ``_run_with_setup_recovery``. A task that poisoned the runtime or left the
    browser dead restarts it before the next task.
    """

    def __init__(
        self,
        browser_args: argparse.Namespace,
        profile: str,
        *,
        output: Path,
        task_timeout_ms: int,
        bound_row,
        execute_task,
    ) -> None:
        self._browser_args = browser_args
        self._profile = profile
        self._output = output
        self._task_timeout_ms = task_timeout_ms
        self._bound_row = bound_row
        self._execute_task = execute_task
        self._endpoint = ""
        self._process: subprocess.Popen | None = None
        self._previous: dict | None = None

    def __enter__(self) -> LocalBrowserBackend:
        self._process = self._start()
        return self

    def __exit__(self, *_exc) -> None:
        assert self._process is not None
        stop_browser(self._process)

    def _start(self) -> subprocess.Popen:
        process, self._endpoint = start_local_browser(self._browser_args, self._profile)
        return process

    def _restart(self, current: subprocess.Popen) -> subprocess.Popen:
        stop_browser(current)
        return self._start()

    def run(self, _engine: str, frozen: dict, _attempt: int) -> dict:
        assert self._process is not None
        previous = self._previous
        if previous is not None and (
            previous.get("runtime_poisoned") or self._process.poll() is not None
        ):
            self._process = self._restart(self._process)
        task_id = frozen["task_id"]
        row = self._bound_row(frozen)
        outcome, self._process = _run_with_setup_recovery(
            task_id=task_id,
            task_dir=self._output / f"task-{task_id}",
            process=self._process,
            restart_browser=self._restart,
            run_task=lambda: self._execute_task(frozen, row, self._endpoint),
            row=row,
            task_timeout_ms=self._task_timeout_ms,
        )
        self._previous = outcome
        return outcome


class HostedBrowserBackend:
    """Execution backend for a hosted CDP browser.

    Each task runs in a forked worker behind a whole-task watchdog, and
    persisted errors never carry the hosted endpoint or its credentials.
    """

    def __init__(
        self,
        *,
        output: Path,
        task_timeout_ms: int,
        endpoint: str,
        headers: dict[str, str],
        runtime_metadata: dict[str, str],
        bound_row,
        execute_task,
        recover_runtime=None,
        runtime_recovered: bool = False,
    ) -> None:
        self._output = output
        self._task_timeout_ms = task_timeout_ms
        self._endpoint = endpoint
        self._headers = headers
        self._runtime_metadata = runtime_metadata
        self._bound_row = bound_row
        self._execute_task = execute_task
        self._previous: dict | None = None
        self._recover_runtime = recover_runtime
        progress = output / "progress.jsonl"
        if progress.is_file():
            rows = [json.loads(line) for line in progress.read_text(encoding="utf-8").splitlines()
                    if line.strip()]
            if rows:
                self._previous = rows[-1]
        if runtime_recovered:
            self._previous = None

    def run(self, _engine: str, frozen: dict, _attempt: int) -> dict:
        if self._previous is not None and (
            self._previous.get("runtime_poisoned")
            or self._previous.get("status") == "candidate_setup_failure"
        ):
            if self._recover_runtime is not None:
                self._recover_runtime()
            else:
                raise RuntimeError(
                    "Recover the hosted browser before resuming the remaining tasks; "
                    f"task {self._previous['task_id']} evidence has been preserved"
                )
        task_id = frozen["task_id"]
        row = self._bound_row(frozen)
        outcome = _run_remote_with_setup_recovery(
            task_id=task_id,
            task_dir=self._output / f"task-{task_id}",
            row=row,
            task_timeout_ms=self._task_timeout_ms,
            runtime_metadata=self._runtime_metadata,
            remote_endpoint=self._endpoint,
            remote_headers=self._headers,
            run_task=lambda: self._execute_task(frozen, row, self._endpoint, self._headers),
            recover_runtime=self._recover_runtime,
        )
        if outcome.get("error"):
            outcome["error"] = sanitize_remote_text(
                str(outcome["error"]), self._endpoint, self._headers
            )
        self._previous = outcome
        return outcome


def _bound_catalog_row(catalog: dict, frozen: dict, portable_tasks: dict, sites: dict) -> dict:
    task_id = frozen["task_id"]
    source_actions = (
        list(portable_tasks[task_id].tool_calls)
        if frozen["mode"] == "portable"
        else frozen["source_actions"]
    )
    source_actions = apply_action_overrides(
        source_actions,
        catalog_action_overrides(catalog, frozen),
        task_id=task_id,
    )
    return {
        **frozen,
        "source_site_urls": {
            site.value: url for site, url in row_source_sites(catalog, frozen).items()
        },
        "actions": rebind_remote_calls(
            source_actions,
            sites,
            set(TRUSTED_RECORDED_HOSTS),
            row_source_sites(catalog, frozen),
        ),
        "readiness": list(frozen.get("readiness") or []),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--catalog",
        type=Path,
        help="Frozen deployment-bound catalog; defaults to the locked public input",
    )
    parser.add_argument(
        "--portable-suite", type=Path, help="Defaults to the locked public portable suite"
    )
    parser.add_argument("--action-overrides", type=Path)
    parser.add_argument("--site-map", type=Path, required=True)
    parser.add_argument("--site-reset-receipt", type=Path, required=True)
    parser.add_argument("--environment-profile", type=Path, required=True)
    parser.add_argument("--binary", type=Path)
    parser.add_argument(
        "--engine",
        choices=BROWSERS.names(),
        default=reference_engine(),
    )
    parser.add_argument(
        "--credential-env-file",
        type=Path,
        default=repository_root(Path(__file__)) / ".env",
        help=(
            "file for WebArena routing, deployment and gateway variables, read after the "
            "exported environment; hosted-browser credentials come only from this file and are "
            "never persisted. WebArena site accounts always come from the repository .env"
        ),
    )
    parser.add_argument("--backend", choices=("browsertool", "playwright"), default="browsertool")
    parser.add_argument("--cowagent", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--runtime-recovery", type=Path,
        help="Explicit restart/readiness profile for unattended hosted-browser recovery",
    )
    parser.add_argument(
        "--status-receipt", type=Path,
        help="Write a machine-readable running, complete, interrupted or failed receipt",
    )
    parser.add_argument(
        '--runtime-recovered-after-task', type=int,
        help='Confirm an operator restarted the hosted runtime after this task; '
             'resume still verifies the pinned browser identity',
    )
    parser.add_argument(
        "--action-timeout-ms", help="Positive milliseconds or 'task' for the remaining task budget"
    )
    parser.add_argument(
        "--navigation-wait-until", choices=("domcontentloaded", "load"),
        help="Default navigation readiness for Playwright; explicit action waits take priority",
    )
    parser.add_argument(
        "--task-timeout-ms",
        type=int,
        help=(
            "per-task execution budget; local engines additionally terminate an "
            "unresponsive browser process"
        ),
    )
    parser.add_argument("--task-from", type=int)
    parser.add_argument("--task-to", type=int)
    parser.add_argument(
        "--task-id",
        type=int,
        action="append",
        help="replay only these catalog tasks, supplied once each in catalog order",
    )
    parser.add_argument(
        "--task-selection",
        type=Path,
        help="JSON selection for a large unresolved-only replay",
    )
    args = parser.parse_args()
    try:
        if args.task_timeout_ms is None:
            args.task_timeout_ms = int(
                local_setting("WEBSTONE_REPLAY_TASK_TIMEOUT_MS", args.credential_env_file)
                or 600_000
            )
        action_limit = args.action_timeout_ms
        if action_limit is None:
            action_limit = local_setting(
                "WEBSTONE_REPLAY_ACTION_TIMEOUT_MS", args.credential_env_file
            ) or "45000"
        args.action_timeout_ms = (
            args.task_timeout_ms if action_limit == "task" else int(action_limit)
        )
    except ValueError as exc:
        parser.error(str(exc))
    if args.navigation_wait_until is not None and args.backend != "playwright":
        parser.error("--navigation-wait-until requires --backend playwright")
    if args.status_receipt is None:
        _execute_catalog(args)
        _require_complete_catalog(args.output)
        return
    from harness.workflow import atomic_json

    receipt = args.status_receipt.resolve()
    temporary = receipt.with_suffix(receipt.suffix + '.tmp')
    output = args.output.resolve()
    selected = [path.resolve() for key, path in vars(args).items()
                if isinstance(path, Path) and key not in {'status_receipt', 'output'}]
    for target in (receipt, temporary):
        if (target == output or output in target.parents
                or any(target == path or target in path.parents or path in target.parents
                       or (target.exists() and path.exists() and target.samefile(path))
                       for path in selected)):
            parser.error('--status-receipt must be separate from run artifacts and inputs')
    if receipt.exists():
        try:
            previous_status = json.loads(receipt.read_text(encoding='utf-8'))
        except (ValueError, OSError):
            parser.error('--status-receipt may replace only a catalog status receipt')
        if (not isinstance(previous_status, dict)
                or previous_status.get('schema') != 'webstone_catalog_status/1'):
            parser.error('--status-receipt may replace only a catalog status receipt')
    status = {"schema": "webstone_catalog_status/1", "status": "running"}
    atomic_json(args.status_receipt, status)
    try:
        _execute_catalog(args)
        status.update(status="complete", **_require_complete_catalog(args.output))
    except BaseException as error:
        status.update(status="interrupted" if isinstance(error, KeyboardInterrupt) else "failed",
                      error_type=type(error).__name__)
        atomic_json(args.status_receipt, status)
        raise
    atomic_json(args.status_receipt, status)


def _require_complete_catalog(output: Path) -> dict:
    inputs = json.loads((output / "inputs.json").read_text(encoding="utf-8"))
    progress = output / "progress.jsonl"
    rows = ([json.loads(line) for line in progress.read_text(encoding="utf-8").splitlines()
             if line] if progress.is_file() else [])
    if ([row["task_id"] for row in rows] != inputs["execution_order"]
            or any(row.get("status") == "candidate_setup_failure" for row in rows)):
        raise RuntimeError("Catalog has unexecuted tasks; collection is incomplete")
    return {"completed_tasks": len(rows),
            "passed_tasks": sum(row.get("status") == "pass" for row in rows)}


def _recovery_binding(progress: Path, metadata: dict) -> dict | None:
    if not progress.is_file():
        return None
    rows = [json.loads(line) for line in progress.read_text(encoding='utf-8').splitlines()
            if line.strip()]
    previous = rows[-1] if rows else {}
    if not (previous.get('runtime_poisoned')
            or previous.get('status') == 'candidate_setup_failure'):
        return None
    return {'task_id': previous['task_id'], 'progress_sha256': file_sha256(progress),
            'runtime_metadata': metadata}


def _record_verified_recovery(output: Path, progress: Path, metadata: dict) -> None:
    from harness.workflow import atomic_json

    binding = _recovery_binding(progress, metadata)
    if binding is not None:
        atomic_json(output / 'runtime-confirmation.json', {
            'schema': 'webstone_hosted_recovery_confirmation/1', **binding,
        })


def _has_verified_recovery(output: Path, progress: Path, metadata: dict) -> bool:
    binding = _recovery_binding(progress, metadata)
    if binding is None:
        return False
    saved = unlinked_path(output / 'runtime-confirmation.json')
    if saved.is_file():
        try:
            record = json.loads(saved.read_text(encoding='utf-8'))
            if (record.get('schema') == 'webstone_hosted_recovery_confirmation/1'
                    and all(record.get(key) == value for key, value in binding.items())):
                return True
        except (ValueError, AttributeError):
            pass
    legacy = unlinked_path(output / 'manual-runtime-recoveries.jsonl')
    if legacy.is_file():
        for line in legacy.read_text(encoding='utf-8').splitlines():
            try:
                record = json.loads(line)
                if all(record.get(key) == value for key, value in binding.items()):
                    return True
            except (ValueError, AttributeError):
                continue
    return False


def _execute_catalog(args: argparse.Namespace) -> None:
    select_env_file(args.credential_env_file)
    if args.catalog is None and args.action_overrides is not None:
        raise ValueError('--action-overrides requires an explicit qualified --catalog')
    webarena_runtime = verify_webarena_runtime_source()
    if args.action_timeout_ms < 1:
        raise ValueError("action timeout must be positive")
    if args.task_timeout_ms < 1:
        raise ValueError("task timeout must be positive")
    adapter = BROWSERS.get(args.engine)
    runtime_recovered = False
    if args.runtime_recovered_after_task is not None and adapter.hosted_cdp is None:
        raise ValueError('Manual runtime recovery applies only to hosted browsers')
    recovery = None
    if args.runtime_recovery is not None:
        if adapter.hosted_cdp is None:
            raise ValueError("Local browsers already own their restart lifecycle")
        from harness.workflow import RuntimeRecovery

        recovery = RuntimeRecovery(args.runtime_recovery, args.output / "runtime-recovery.json")
        previous_inputs = args.output / "inputs.json"
        if previous_inputs.is_file() and (
            json.loads(previous_inputs.read_text(encoding="utf-8")).get("runtime_recovery_sha256")
            != recovery.digest
        ):
            raise ValueError("Runtime recovery profile changed during the run")
    if adapter.hosted_cdp is not None:
        if args.backend != "playwright":
            raise ValueError(f"{adapter.label} trajectory replay requires the Playwright backend")
        if args.binary is not None:
            raise ValueError(f"{adapter.label} is remote and does not accept --binary")
        remote_endpoint, remote_headers, remote_binding = _hosted_cdp_config(
            args.credential_env_file.expanduser(), adapter
        )
        # The probe opens a hosted browser, so check accounts, the reset receipt and the
        # environment profile first. Catalog and resume checks still run after it.
        require_site_credentials(load_remote_sites(args.site_map))
        validate_environment_preparation(args.site_reset_receipt, args.environment_profile)
        _load_environment_profile(
            args.environment_profile, args.engine, args.credential_env_file.expanduser()
        )
        try:
            try:
                remote_binding["runtime_metadata"] = _probe_hosted_runtime(
                    adapter, remote_endpoint, remote_headers
                )
            except Exception as error:
                if recovery is None or _authorization_error(error):
                    raise
                remote_binding["runtime_metadata"] = _recover_hosted_runtime(
                    recovery, adapter, remote_endpoint, remote_headers
                )
                runtime_recovered = True
        except Exception as exc:
            raise RuntimeError(
                sanitize_remote_text(str(exc), remote_endpoint, remote_headers)
            ) from None
    else:
        if args.binary is None:
            raise ValueError("local replay engines require a browser --binary")
        remote_endpoint = None
        remote_headers = None
        remote_binding = None
    if args.backend == "browsertool":
        if args.cowagent is None or not args.cowagent.is_dir():
            raise ValueError("BrowserTool backend requires --cowagent repository")
        if str(args.cowagent) not in sys.path:
            sys.path.insert(0, str(args.cowagent))
    default_catalog = args.catalog is None
    with tempfile.TemporaryDirectory() as staging:
        from harness.trajectory_replay.report_inputs import replay_input_path
        if args.catalog is None:
            from harness.trajectory_replay.catalog_binding import current_catalog_inputs
            args.catalog, args.portable_suite = current_catalog_inputs(
                args.site_map, Path(staging) / 'input-catalog.json', suite_path=args.portable_suite)
        else:
            args.portable_suite = replay_input_path(args.portable_suite, current='full-portable')
        catalog, sites, portable_tasks = load_catalog_inputs(
            args.catalog,
            args.portable_suite,
            args.site_map,
            action_overrides_path=args.action_overrides,
        )
        if args.action_overrides is None and (
            catalog.get("action_overrides_sha256") is not None
            or any(row.get("action_overrides") is not None for row in catalog.get("rows") or [])
        ):
            raise ValueError("catalog requires its versioned action overrides input")
        credential_env_file = args.credential_env_file.expanduser()
        validate_environment_preparation(args.site_reset_receipt, args.environment_profile)
        environment_profile = _load_environment_profile(
            args.environment_profile, args.engine, credential_env_file
        )
        require_site_credentials(sites)
        corrections = load_corrections()
        if "corrections_sha256" in catalog:
            corrections = catalog_corrections(catalog["corrections_sha256"])
        benchmark = remote_benchmark(sites)
        if args.task_selection is not None and args.task_id:
            raise ValueError("task selection file cannot be combined with explicit task IDs")
        selected = (
            _load_task_selection(args.task_selection) if args.task_selection else args.task_id
        )
        ids = _task_ids(list(catalog["task_ids"]), args.task_from, args.task_to, selected)
        resets = environment_profile.get("reset_before_task_ids", [])
        if not isinstance(resets, list) or any(type(i) is not int for i in resets):
            raise ValueError("reset boundaries must be integer task IDs")
        if resets:
            _task_ids(list(catalog["task_ids"])[1:], None, None, resets)
            if set(resets).intersection(ids[1:]):
                raise ValueError("catalog segment crosses a declared site reset")
        root = repository_root(Path(__file__))
        binding = {
            "schema": RUN_SCHEMA,
            "collection": collection_identity("webarena-replay"),
            "catalog_sha256": file_sha256(args.catalog),
            "portable_suite_sha256": file_sha256(args.portable_suite),
            "site_map_sha256": file_sha256(args.site_map),
            "site_reset_receipt_sha256": file_sha256(args.site_reset_receipt),
            "environment_profile_sha256": file_sha256(args.environment_profile),
            "binary_sha256": file_sha256(args.binary) if args.binary is not None else None,
            "engine": args.engine,
            "backend": args.backend,
            "action_timeout_ms": args.action_timeout_ms,
            "task_timeout_ms": args.task_timeout_ms,
            "runtime_phase_timeout_policy": "remaining_task_budget",
            "corrections_sha256": corrections.source_sha256,
            **({"catalog_corrections_sha256": catalog["corrections_sha256"]}
               if "corrections_sha256" in catalog else {}),
            "webarena_revision": webarena_runtime.revision,
            "runner_revision": subprocess.check_output(
                ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
            ).strip(),
            "cowagent_revision": (
                subprocess.check_output(
                    ["git", "-C", str(args.cowagent), "rev-parse", "HEAD"], text=True
                ).strip()
                if args.backend == "browsertool"
                else None
            ),
            "execution_order": ids,
            "site_reset_between_tasks": False,
            "run_count_per_task": 1,
            "task_selection_sha256": (
                file_sha256(args.task_selection) if args.task_selection is not None else None
            ),
        }
        if resets:
            binding["reset_before_task_ids"] = resets
        browser_env = {
            key: os.environ[key] for key in adapter.local_runtime_env if key in os.environ
        }
        if browser_env:
            binding["browser_environment"] = browser_env
        if args.navigation_wait_until is not None:
            binding["navigation_wait_until"] = args.navigation_wait_until
        if recovery is not None:
            binding["runtime_recovery_sha256"] = recovery.digest
        if "host_overrides" in environment_profile and "host_overrides_env" in environment_profile:
            # The profile bytes only name the routing variables; bind the resolved values.
            binding["environment_host_overrides_sha256"] = hashlib.sha256(
                json.dumps(environment_profile["host_overrides"], sort_keys=True).encode()
            ).hexdigest()
        prepared_catalog = args.catalog.read_bytes() if default_catalog else None
    if remote_binding is not None:
        binding["remote_browser"] = remote_binding
        binding["request_bridge"] = {
            "kind": "local_http_fulfill/1",
            **({"native_network_fallback": True}
               if remote_binding.get("native_network_fallback") is True else {}),
            "origins": sorted(
                {
                    f"{urlsplit(url).scheme}://{urlsplit(url).netloc}"
                    for url in sites.values()
                }
            ),
        }
    if args.action_overrides is not None:
        binding["action_overrides_sha256"] = file_sha256(args.action_overrides)
    binding_path = args.output / "inputs.json"
    if binding_path.exists():
        prior = json.loads(binding_path.read_text(encoding="utf-8"))
        if "collection" not in prior:
            binding.pop("collection")
        if prior != binding:
            raise ValueError("resumed run inputs changed")
    os.umask(0o077)
    args.output.mkdir(parents=True, exist_ok=True)
    if default_catalog:
        from harness.safety import write_new_file
        args.catalog = args.output / 'input-catalog.json'
        if args.catalog.is_symlink():
            raise ValueError('catalog input binding cannot be symlinked')
        if args.catalog.exists():
            if args.catalog.read_bytes() != prepared_catalog:
                raise ValueError('existing run uses a different catalog input binding')
        else:
            write_new_file(args.catalog, prepared_catalog)
    if not binding_path.exists():
        binding_path.write_text(json.dumps(binding, indent=2) + "\n", encoding="utf-8")
    progress = args.output / "progress.jsonl"
    done = _recover_completed_attempts(args.output, progress, ids)
    pending = [
        row for row in catalog["rows"] if row["task_id"] in ids and row["task_id"] not in done
    ]
    if not pending:
        return

    def bound_row(frozen: dict) -> dict:
        return _bound_catalog_row(catalog, frozen, portable_tasks, sites)

    def execute_task(
        frozen: dict,
        row: dict,
        endpoint: str,
        cdp_headers: dict[str, str] | None = None,
    ) -> dict:
        task_id = frozen["task_id"]
        task_origins = _task_origins(benchmark, task_id, sites)
        return run_replay_task(
            task_id=task_id,
            row=row,
            benchmark=benchmark,
            endpoint=endpoint,
            output=args.output,
            run_id=args.output.name,
            origins=task_origins,
            sites=sites,
            catalog=corrections,
            portable_task=(
                portable_tasks[task_id] if frozen["mode"] == "portable" else None
            ),
            portable_action_timeout_ms=args.action_timeout_ms,
            **({"navigation_wait_until": args.navigation_wait_until}
               if args.navigation_wait_until is not None else {}),
            backend=args.backend,
            engine=args.engine,
            cdp_headers=cdp_headers,
            expected_runtime_metadata=(
                remote_binding["runtime_metadata"]
                if remote_binding is not None
                else None
            ),
            **_request_bridge_options(
                environment_profile, args.engine, task_origins, remote_binding
            ),
            task_timeout_ms=args.task_timeout_ms,
        )

    def record_outcome(outcome: dict) -> None:
        _append(progress, outcome)
        print(
            json.dumps(
                {
                    key: value
                    for key, value in outcome.items()
                    if key not in {"error", "evidence_sha256"}
                },
                ensure_ascii=False,
            ),
            flush=True,
        )

    engines = (args.engine,)
    if remote_endpoint is not None:
        assert remote_headers is not None and remote_binding is not None
        if runtime_recovered:
            _record_verified_recovery(args.output, progress, remote_binding['runtime_metadata'])
        if args.runtime_recovered_after_task is not None:
            rows = [json.loads(line) for line in progress.read_text(encoding='utf-8').splitlines()
                    if line.strip()] if progress.exists() else []
            previous = rows[-1] if rows else {}
            if (previous.get('task_id') != args.runtime_recovered_after_task
                    or not (previous.get('runtime_poisoned')
                            or previous.get('status') == 'candidate_setup_failure')):
                raise ValueError('Manual recovery must name the last interrupted hosted task')
            _append(args.output / 'manual-runtime-recoveries.jsonl', {
                'task_id': args.runtime_recovered_after_task,
                'progress_sha256': file_sha256(progress),
                'runtime_metadata': remote_binding['runtime_metadata'],
            })
            _record_verified_recovery(args.output, progress, remote_binding['runtime_metadata'])
            runtime_recovered = True
        runtime_recovered = runtime_recovered or _has_verified_recovery(
            args.output, progress, remote_binding['runtime_metadata'],
        )

        def recover_and_verify() -> None:
            assert recovery is not None
            metadata = _recover_hosted_runtime(recovery, adapter, remote_endpoint, remote_headers,
                                                expected=remote_binding["runtime_metadata"])
            _record_verified_recovery(args.output, progress, metadata)

        hosted = HostedBrowserBackend(
            output=args.output,
            task_timeout_ms=args.task_timeout_ms,
            endpoint=remote_endpoint,
            headers=remote_headers,
            runtime_metadata=remote_binding["runtime_metadata"],
            bound_row=bound_row,
            execute_task=execute_task,
            recover_runtime=recover_and_verify if recovery is not None else None,
            runtime_recovered=runtime_recovered,
        )
        replay_attempts(pending, engines, hosted.run, max_retries=0, record=record_outcome)
        return

    browser_args = argparse.Namespace(
        engine=args.engine,
        binary=args.binary,
        host_resolver_rules=_host_resolver_rules(environment_profile, args.engine),
    )
    with (
        tempfile.TemporaryDirectory(prefix="webarena-catalog-") as profile,
        LocalBrowserBackend(
            browser_args,
            profile,
            output=args.output,
            task_timeout_ms=args.task_timeout_ms,
            bound_row=bound_row,
            execute_task=execute_task,
        ) as local,
    ):
        replay_attempts(pending, engines, local.run, max_retries=0, record=record_outcome)
