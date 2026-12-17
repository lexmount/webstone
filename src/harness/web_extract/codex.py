"""Native Codex subagent transport; extraction and scoring stay with their owners."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import re
import selectors
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from harness.process_ownership import (
    identity_signals_available,
    owned_environment,
    terminate_process_owner,
)
from harness.record_io import file_sha256, json_dumps
from harness.web_extract import source_scope

PROMPT = (
    "Extract according to the query and schema using your available tools. "
    "Do not access benchmark answers, prior runs, or other cases. Do not delegate. "
    "Your final reply must be only the JSON object matching the schema."
)
SETUP_SECONDS = 90
CLEANUP_SECONDS = 10


def prerequisites():
    return ([] if shutil.which("codex") else ["Codex CLI executable"]) + (
        [] if identity_signals_available() else ["Identity-safe process cleanup"]
    )


def validate_options(options):
    if options.get("prompt_mode", "source-qualified") not in ("source-qualified", "natural-json"):
        raise ValueError("Unsupported Codex prompt mode")
    identity = options.get("runtime_identity", {})
    if not identity.get("version") or not identity.get("cli_sha256"):
        raise ValueError("Codex requires a frozen runtime_identity: version and cli_sha256")
    if options.get("reasoning_effort", "low") not in {"low", "medium", "high"}:
        raise ValueError("Unsupported Codex reasoning effort")
    if not isinstance(options.get("model", "gpt-6-luna"), str):
        raise ValueError("Codex model must be a string")


class AppServer:
    """Bounded JSON-RPC transport with an append-only private protocol receipt."""

    def __init__(self, cli, config, cwd):
        self.events = []
        self.cleanup_error = None
        self.inbox = queue.Queue()
        self.sequence = 0
        self.stash = []
        self.stderr = tempfile.TemporaryFile()
        self.owner, environment = owned_environment()
        args = [cli, "app-server"]
        for key, value in config.items():
            args.extend(["-c", key + "=" + json.dumps(value)])
        self.process = subprocess.Popen(
            args, cwd=cwd, env=environment, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=self.stderr, start_new_session=True,
        )
        os.set_blocking(self.process.stdin.fileno(), False)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            for line in self.process.stdout:
                # Physical LF records only: page text may contain Unicode line separators.
                self.inbox.put((time.monotonic(), json.loads(line)))
        except Exception as error:
            self.inbox.put(error)
        finally:
            self.inbox.put(EOFError("Codex App Server closed its output"))

    def send(self, message, deadline):
        self.events.append({"direction": "client", "message": message})
        remaining = memoryview((json.dumps(message) + "\n").encode())
        with selectors.DefaultSelector() as writable:
            writable.register(self.process.stdin, selectors.EVENT_WRITE)
            while remaining:
                budget = deadline - time.monotonic()
                if budget <= 0 or not writable.select(budget):
                    raise TimeoutError("Codex write deadline exceeded")
                try:
                    count = os.write(self.process.stdin.fileno(), remaining)
                except BlockingIOError:
                    continue
                if not count:
                    raise BrokenPipeError("Codex input closed")
                remaining = remaining[count:]

    def receive(self, deadline):
        remaining = deadline - time.monotonic()
        try:
            value = self.inbox.get(timeout=max(0, remaining))
        except queue.Empty as error:
            raise TimeoutError("Codex event deadline exceeded") from error
        if isinstance(value, Exception):
            raise value
        at, message = value
        if at > deadline:
            self.stash.append(value)
            raise TimeoutError("Codex event arrived after the deadline")
        self.events.append({"direction": "server", "monotonic": at, "message": message})
        if "id" in message and "method" in message:
            self.send({"id": message["id"], "error": {
                "code": -32000, "message": "Interactive requests are disabled for evaluation",
            }}, deadline)
        return at, message

    def rpc(self, method, params, deadline):
        self.sequence += 1
        request_id = self.sequence
        self.send({"id": request_id, "method": method, "params": params}, deadline)
        while True:
            at, message = self.receive(deadline)
            if message.get("id") == request_id and "method" not in message:
                if "error" in message:
                    raise RuntimeError("Codex RPC failed: " + json.dumps(message["error"]))
                return message["result"]
            self.stash.append((at, message))

    def next_event(self, deadline):
        return self.stash.pop(0) if self.stash else self.receive(deadline)

    def close(self):
        try:
            self.process.stdin.close()
        except BrokenPipeError:
            pass
        stopped = terminate_process_owner(self.owner, timeout=CLEANUP_SECONDS)
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            stopped = False
        self.reader.join(timeout=1)
        if self.reader.is_alive():
            stopped = False
        else:
            self.process.stdout.close()
        self.stderr.seek(0)
        stderr = self.stderr.read().decode(errors="replace")
        self.stderr.close()
        if not stopped:
            self.cleanup_error = "Codex process ownership cleanup could not be confirmed"
        return stderr



class Session:
    """One run-owned server and dispatcher, with a fresh native child per task."""

    def __init__(self, run=None):
        self.id = uuid.uuid4().hex
        self.run = run
        self.workspace = tempfile.TemporaryDirectory(prefix="webstone-codex-")
        self.server = self.parent = self.parent_thread = self.config = None
        self.parent_offset = 0
        self.children = set()
        if run is not None and (run / "calls.journal.jsonl").exists():
            for line in (run / "calls.journal.jsonl").read_text(encoding="utf-8").splitlines():
                entry = json.loads(line)
                row = json.loads((run / entry["path"]).read_text(encoding="utf-8"))
                child = row.get("codex", {}).get("child_id")
                if child:
                    self.children.add(child)
        self.calls = 0
        self.failed = False
        self.receipt = None
        self.startup_protocol = []
        self.startup_seconds = 0

    def acquire(self, cli, config, deadline):
        if self.failed:
            raise RuntimeError("Codex session stopped; reconciliation is required")
        if self.server is not None:
            if config != self.config:
                raise ValueError("Codex configuration changed inside a collection")
            return
        started = time.monotonic()
        self.config = config
        self.server = AppServer(cli, config, self.workspace.name)
        server = self.server
        server.rpc("initialize", {"clientInfo": {"name": "webstone", "version": "1"},
                                  "capabilities": {"experimentalApi": True}}, deadline)
        server.send({"method": "initialized", "params": {}}, deadline)
        state = self.run / "dispatcher.json" if self.run else None
        params = {"cwd": self.workspace.name, "model": config["model"],
                  "approvalPolicy": "never", "sandbox": "workspace-write"}
        if state is not None and state.exists():
            if state.is_symlink():
                raise ValueError("Unsafe dispatcher state")
            params["threadId"] = json.loads(state.read_text(encoding="utf-8"))["id"]
        self.parent_thread = server.rpc(
            "thread/resume" if "threadId" in params else "thread/start", params, deadline)["thread"]
        self.parent = self.parent_thread["id"]
        if "threadId" in params and self.parent != params["threadId"]:
            raise ValueError("Codex resumed a different dispatcher")
        if state is not None and not state.exists():
            with state.open("x", encoding="utf-8") as stream:
                stream.write(json_dumps({"id": self.parent}))
        self.startup_protocol = list(server.events)
        self.startup_seconds = time.monotonic() - started
        # A new App Server thread may not materialize its rollout until turn/start.
        # Resumed threads must retain their existing history; a missing file is an error.
        self.parent_offset = (Path(self.parent_thread["path"]).stat().st_size
                              if "threadId" in params else 0)

    def close(self):
        started = time.monotonic()
        stderr, error = "", None
        try:
            if self.server is not None:
                stderr = self.server.close()
                error = self.server.cleanup_error
        except Exception as failure:
            error = str(failure)
        try:
            self.workspace.cleanup()
        except Exception as failure:
            error = error or str(failure)
        self.receipt = {"session_id": self.id, "parent_id": self.parent,
                        "calls": self.calls, "stderr": stderr,
                        "startup_protocol": self.startup_protocol, "cleanup_error": error,
                        "startup_seconds": self.startup_seconds,
                        "cleanup_seconds": time.monotonic() - started}


@contextmanager
def collection_scope(options, policy=None, run=None):
    """Reuse a single dispatcher for the declared serial collection; never restart silently."""
    if policy is not None and (policy.max_in_flight != 1 or policy.backend != "thread"):
        raise ValueError("A shared dispatcher requires a serial thread execution policy")
    session = Session(run)
    try:
        yield session
    finally:
        session.close()
        if session.receipt["cleanup_error"]:
            raise RuntimeError("Codex process cleanup is unresolved; calls retained")


@contextmanager
def _request_session(existing=None):
    if existing is not None:
        if existing.failed:
            raise RuntimeError("Codex session stopped; reconciliation is required")
        yield existing
    else:
        session = Session()
        try:
            yield session
        finally:
            # The one-call caller still needs its confirmed answer if teardown fails.
            session.close()



def dispatch_receipt(calls, task, model, effort):
    """Check visible dispatch fields without pretending an opaque envelope is plaintext."""
    spawns = [json.loads(call["arguments"]) for call in calls if call.get("name") == "spawn_agent"]
    if (len(spawns) != 1
            or any(call.get("name") not in {"spawn_agent", "wait_agent"} for call in calls)
            or any(args.get("fork_turns") != "none" or args.get("model") != model
                   or args.get("reasoning_effort") != effort for args in spawns)):
        raise ValueError("Dispatcher violated the fresh native subagent contract")
    message = spawns[0].get("message")
    if message == task:
        status = "plaintext-verified"
    else:
        try:
            token = base64.urlsafe_b64decode(message.encode("ascii"))
            opaque = (len(token) >= 73 and token[0] == 128 and (len(token) - 57) % 16 == 0)
        except (AttributeError, ValueError, UnicodeError):
            opaque = False
        if not opaque:
            raise ValueError("Dispatcher changed the visible task")
        status = "opaque-native-envelope-not-plaintext-verified"
    return {"spawns": [{k: v for k, v in args.items() if k != "message"} for args in spawns],
            "task": {"status": status,
                     "intended_sha256": hashlib.sha256(task.encode()).hexdigest(),
                     "recorded_sha256": hashlib.sha256(message.encode()).hexdigest()},
            "calls": calls}

def stop_dispatcher(server, parent, turn):
    """Wait for the current dispatch turn to end before admitting another task."""
    def completed():
        return any(e["direction"] == "server" and e["message"].get("method") == "turn/completed"
                   and e["message"].get("params", {}).get("threadId") == parent
                   and e["message"]["params"]["turn"]["id"] == turn for e in server.events)

    deadline = time.monotonic() + 5
    if completed():
        return
    try:
        server.rpc("turn/interrupt", {"threadId": parent, "turnId": turn}, deadline)
    except RuntimeError:
        if not completed():
            raise
    while not completed():
        server.stash.append(server.receive(deadline))


def collect_child(server, parent, timeout, setup_deadline, parent_turn=None):
    """Accept exactly one native child and one completed final reply, never JSON-looking prose."""
    child = turn = started = completed = None
    usage = None
    finals = []
    timed_out = False
    interrupt_requests = 0
    while completed is None:
        deadline = setup_deadline if started is None else started + timeout
        if timed_out:
            deadline += 5
        try:
            at, message = server.next_event(deadline)
        except TimeoutError:
            if started is None or timed_out:
                raise
            server.send({"id": "timeout-interrupt", "method": "turn/interrupt",
                         "params": {"threadId": child, "turnId": turn}}, deadline + 5)
            timed_out = True
            interrupt_requests += 1
            continue
        params = message.get("params", {})
        method = message.get("method")
        tid = params.get("threadId")
        if method == "turn/started" and tid != parent:
            if child is not None:
                raise ValueError("Expected exactly one fresh subagent turn")
            child, turn, started = tid, params["turn"]["id"], at
        if tid != child or child is None:
            if (method == "turn/completed" and tid == parent and started is None
                    and (parent_turn is None or params["turn"]["id"] == parent_turn)):
                raise ValueError("Dispatcher ended without a native subagent")
            continue
        if method == "thread/tokenUsage/updated":
            usage = params["tokenUsage"]
        if method == "item/completed" and params.get("turnId") == turn:
            item = params.get("item", {})
            if item.get("type") == "agentMessage" and item.get("phase") == "final_answer":
                finals.append(item["text"])
        if method == "turn/completed" and params["turn"]["id"] == turn:
            completed = at
            timed_out = timed_out or completed > started + timeout
            status = params["turn"]["status"]
            duration_ms = params["turn"].get("durationMs")
            native_error = params["turn"].get("error")
    error = None
    if timed_out or status != "completed":
        error = "Codex child " + ("timed out" if timed_out else status)
    elif len(finals) != 1:
        error = "Expected exactly one final_answer"
    return {
        "child_id": child, "child_turn_id": turn, "child_status": status,
        "elapsed_seconds": completed - started, "native_duration_ms": duration_ms,
        "started_monotonic": started, "completed_monotonic": completed,
        "child_usage": usage, "final_message_count": len(finals),
        "response_text": finals[0] if len(finals) == 1 else None,
        "error": error, "native_error": native_error, "timed_out": timed_out,
        "stop_admission": bool(native_error and re.search(
            r"usage.?limit|quota|rate.?limit|unauthorized|permission.?denied|authentication|credit",
            json.dumps(native_error), re.I)),
        "child_interrupt_requests": interrupt_requests, "child_followups": 0,
    }


def render_task(url, prompt, schema, options):
    """Render only participant inputs, without changing source qualification."""
    natural = options.get("prompt_mode") == "natural-json"
    instruction = PROMPT if natural else PROMPT + " " + source_scope.INSTRUCTIONS
    formatting = {"separators": (",", ":"), "sort_keys": True} if natural else {}
    return (instruction + "\nURL: " + url + "\nQuery: " + (prompt or "")
            + "\nSchema: " + json_dumps(schema, ensure_ascii=False, **formatting))


def request(method, html, source_url, fixture_url, *, timeout, home, native_options,
            schema=None, prompt=None, collection_context=None):
    """Reuse the collection dispatcher; each task gets one fork_turns=none child."""
    from harness.web_extract.query_contract import strict_json

    validate_options(native_options)
    cli = shutil.which("codex")
    if not cli or not identity_signals_available():
        raise RuntimeError("Codex CLI or identity-safe cleanup is unavailable")
    identity = native_options["runtime_identity"]
    if file_sha256(cli) != identity["cli_sha256"]:
        raise ValueError("Codex CLI differs from the frozen runtime identity")
    if schema is None:
        raise ValueError("Codex extraction requires a schema")
    if not fixture_url:
        raise ValueError("Codex requires the selected live or fixture URL")
    url = fixture_url
    model = native_options.get("model", "gpt-6-luna")
    effort = native_options.get("reasoning_effort", "low")
    task = render_task(url, prompt, schema, native_options)
    config = {
        "model": model, "model_reasoning_effort": "high", "web_search": "live",
        "agents.enabled": True, "agents.default_subagent_model": model,
        "agents.default_subagent_reasoning_effort": effort,
        "agents.max_concurrent_threads_per_session": 16,
        "skills.include_instructions": False, "features.memories": False,
        "features.apps": False, "features.plugins": False,
        "mcp_servers.node_repl.enabled": False, "mcp_servers.computer-use.enabled": False,
        "sandbox_workspace_write.network_access": True,
    }
    total_started = time.monotonic()
    with _request_session(collection_context) as session:
        receipt = None
        source_records = []
        parent = None
        server = session.server
        try:
            deadline = total_started + SETUP_SECONDS
            session.acquire(cli, config, deadline)
            server = session.server
            # Each row retains its own protocol segment, not the preceding tasks.
            server.events = []
            parent = session.parent
            parent_thread = session.parent_thread
            cwd = str(Path(session.workspace.name) / str(session.calls + 1))
            Path(cwd).mkdir()
            agent_name = "extract_case_" + str(len(session.children) + 1)
            dispatcher = (
                f"Spawn exactly one new subagent named {agent_name} with fork_turns=\"none\", "
                f"model={json.dumps(model)}, reasoning_effort={json.dumps(effort)}. "
                "Pass the following task verbatim. Do not solve it, modify its answer, "
                "send follow-up messages or spawn other agents. Wait for the child; "
                "the controller captures its final reply.\n\n" + task
            )
            if native_options.get("prompt_mode") == "natural-json":
                dispatcher = (
                    'Spawn exactly one new subagent with fork_turns="none", '
                    f'model={json.dumps(model)}, and reasoning_effort={json.dumps(effort)}. '
                    'Pass the following task verbatim. Do not solve it, modify its answer, '
                    'send it follow-up messages, or spawn other agents. Wait for the child; '
                    'the controller will capture its final reply.\n\n' + task
                )
            parent_turn = server.rpc("turn/start", {
                "threadId": parent, "cwd": cwd, "effort": "high",
                "input": [{"type": "text", "text": dispatcher}],
                "sandboxPolicy": {"type": "workspaceWrite", "writableRoots": [cwd],
                                  "networkAccess": True},
            }, deadline)["turn"]["id"]
            receipt = collect_child(server, parent, timeout, deadline, parent_turn)
            session.calls += 1
            if receipt["child_id"] in session.children:
                raise ValueError("Dispatcher reused a previous child")
            session.children.add(receipt["child_id"])
            # The child is already finished. Never send its JSON or a saved acknowledgement back.
            try:
                stop_dispatcher(server, parent, parent_turn)
            except Exception as error:
                receipt["dispatcher_cleanup_error"] = str(error)
                receipt["cleanup_unresolved"] = True
                receipt["stop_admission"] = True
                session.failed = True
            child = server.rpc("thread/read", {
                "threadId": receipt["child_id"], "includeTurns": False,
            }, time.monotonic() + 5)["thread"]
            with Path(child["path"]).open(encoding="utf-8") as stream:
                rollout = [json.loads(line) for line in stream if line.strip()]
            source_records = [row for row in rollout if (
                row.get("type") == "response_item"
                and row.get("payload", {}).get("type") in {
                    "function_call", "function_call_output", "custom_tool_call",
                    "custom_tool_call_output"}) or (
                row.get("type") == "event_msg"
                and row.get("payload", {}).get("type") == "item_completed"
                and row["payload"].get("item", {}).get("type", "").lower()
                not in {"agentmessage", "reasoning"})]
            meta = rollout[0]["payload"]
            contexts = [row["payload"] for row in rollout if row.get("type") == "turn_context"]
            receipt["runtime_contexts"] = [
                {key: value for key, value in context.items()
                 if key in {"model", "effort", "reasoning_effort"}}
                for context in contexts
            ]
            spawn = meta.get("source", {}).get("subagent", {}).get("thread_spawn", {})
            if spawn.get("parent_thread_id") != parent or spawn.get("depth") != 1:
                raise ValueError("Runtime did not confirm a depth-one native subagent")
            receipt["native_source"] = meta["source"]
            receipt["model_usage_records"] = [
                row["payload"] for row in rollout if row.get("type") == "token_usage_record"
            ]
            records = receipt["model_usage_records"]
            if records and (len({r["response_id"] for r in records}) != len(records)
                            or any(r["thread_id"] != receipt["child_id"] for r in records)):
                raise ValueError("Invalid child model usage ledger")
            with Path(parent_thread["path"]).open("rb") as stream:
                if Path(parent_thread["path"]).stat().st_size < session.parent_offset:
                    raise ValueError("Dispatcher history was truncated")
                stream.seek(session.parent_offset)
                raw = stream.read()
                session.parent_offset = stream.tell()
            if raw and not raw.endswith(b"\n"):
                raise ValueError("Dispatcher receipt is incomplete")
            parent_records = [json.loads(line) for line in raw.splitlines() if line.strip()]
            calls = [row["payload"] for row in parent_records
                     if row.get("type") == "response_item"
                     and row.get("payload", {}).get("type", "").endswith("_call")]
            dispatch = dispatch_receipt(calls, task, model, effort)
            starts = [e["message"]["params"]["threadId"] for e in (server.events if server else [])
                      if e["direction"] == "server"
                      and e["message"].get("method") == "turn/started"
                      and e["message"]["params"]["threadId"] != parent]
            if starts != [receipt["child_id"]]:
                raise ValueError("Expected exactly one child throughout receipt collection")
            receipt["dispatch_spawns"] = dispatch["spawns"]
            receipt["task_delivery"] = dispatch["task"]
            receipt["dispatch_records"] = dispatch["calls"]
            receipt["parent_id"] = parent
            for context in receipt["runtime_contexts"]:
                if context.get("model") != model or context.get("effort") != effort:
                    raise ValueError("Child model or reasoning effort differs from the contract")
            if not contexts:
                raise ValueError("Child runtime configuration receipt is missing")
            # Include a late usage notification if it arrived during read-only receipt collection.
            usages = [event["message"]["params"]["tokenUsage"] for event in server.events
                      if event["direction"] == "server"
                      and event["message"].get("method") == "thread/tokenUsage/updated"
                      and event["message"]["params"]["threadId"] == receipt["child_id"]]
            if usages:
                receipt["child_usage"] = usages[-1]
            if records and receipt["child_usage"]:
                measured = sum(r["usage"]["total_tokens"] for r in records)
                if measured != receipt["child_usage"]["total"]["totalTokens"]:
                    raise ValueError("Child cumulative usage differs from its model ledger")
            try:
                server.rpc("thread/archive", {"threadId": receipt["child_id"]},
                           time.monotonic() + 5)
            except Exception as error:
                receipt["archive_error"] = str(error)
                receipt["cleanup_unresolved"] = True
                receipt["stop_admission"] = True
                session.failed = True
        except Exception as error:
            server = session.server
            receipt = receipt or {"error": str(error), "elapsed_seconds": None,
                                  "response_text": None, "child_usage": None}
            # Ordinary child failures return a terminal receipt from collect_child.
            # An exception here leaves the execution contract unverified even if cleanup worked.
            receipt["verification_error"] = str(error) or type(error).__name__
            if receipt.get("dispatcher_cleanup_error") and not receipt.get("error"):
                receipt["cleanup_unresolved"] = True
            else:
                receipt["error"] = str(error)
            # Preserve observed child usage even when the transport cannot confirm completion.
            starts = [e["message"]["params"]["threadId"] for e in (server.events if server else [])
                      if e["direction"] == "server"
                      and e["message"].get("method") == "turn/started"
                      and e["message"]["params"]["threadId"] != parent]
            if starts and receipt["child_usage"] is None:
                updates = [e["message"]["params"]["tokenUsage"]
                           for e in (server.events if server else [])
                           if e["direction"] == "server"
                           and e["message"].get("method") == "thread/tokenUsage/updated"
                           and e["message"]["params"]["threadId"] == starts[0]]
                receipt["child_usage"] = updates[-1] if updates else None
                receipt["usage_complete"] = False
            receipt["stop_admission"] = True
            session.failed = True
        finally:
            if receipt and receipt.get("stop_admission"):
                session.failed = True
            stderr = ""
    finished = time.monotonic()
    stderr = session.receipt["stderr"] if session.receipt else ""
    if session.receipt and session.receipt["cleanup_error"]:
        receipt["cleanup_unresolved"] = True
        receipt["stop_admission"] = True
    text = receipt.pop("response_text")
    if receipt["error"]:
        receipt["rejected_final_text"] = text
        text = None
    try:
        payload = strict_json(text) if text is not None else None
    except ValueError:
        payload = None  # Retain the exact invalid answer for the existing scorer; no repair.
    return {
        "state": "response_received" if not receipt["error"] else "call_error",
        "http_status": 200 if not receipt["error"] else None,
        "elapsed_seconds": receipt["elapsed_seconds"],
        "error": receipt["error"], "response": payload,
        **({"response_text": text} if text is not None else {}),
        "provider_usage": receipt["child_usage"] or {},
        "stop_admission": receipt.get("stop_admission", False),
        "cleanup_unresolved": receipt.get("cleanup_unresolved", False),
        "execution_blocked": bool(receipt.get("verification_error")),
        "source_evidence": {"policy": source_scope.POLICY, "target_url": url,
                            "attempt_id": receipt.get("child_id"),
                            "rollout": source_records},
        "source_check": source_scope.inspect(url, source_records),
        "request": {"source_policy": source_scope.POLICY, "source_url": source_url,
                    "fixture_url": fixture_url,
                    "schema": schema, "standalone_prompt": prompt,
                    "task_prompt": {"text": prompt, "location": "subagent.prompt"},
                    "native_options": native_options, "subagent_prompt": task,
                    "runtime_config": config, "input": "url"},
        "codex": {**receipt, "runtime_identity": identity,
                         "operation_seconds": finished - total_started,
                         "setup_seconds": (
                             receipt.get("started_monotonic", finished) - total_started),
                         "cleanup_seconds": finished - receipt.get("completed_monotonic", finished),
                         "measurement_scope": "child turn only; dispatcher and scoring excluded",
                         "protocol": server.events if server else [], "stderr": stderr,
                         "session_id": session.id, "parent_id": parent,
                         "session_lifecycle": "shared-dispatcher/1",
                         **({"session_cleanup": session.receipt} if session.receipt else {})},
    }
