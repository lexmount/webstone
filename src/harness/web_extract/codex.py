"""Native Codex subagent transport; extraction and scoring stay with their owners."""

from __future__ import annotations

import json
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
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

    def send(self, message):
        self.events.append({"direction": "client", "message": message})
        self.process.stdin.write((json.dumps(message) + "\n").encode())
        self.process.stdin.flush()

    def receive(self, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Codex event deadline exceeded")
        try:
            value = self.inbox.get(timeout=remaining)
        except queue.Empty as error:
            raise TimeoutError("Codex event deadline exceeded") from error
        if isinstance(value, Exception):
            raise value
        at, message = value
        self.events.append({"direction": "server", "monotonic": at, "message": message})
        if "id" in message and "method" in message:
            self.send({"id": message["id"], "error": {
                "code": -32000, "message": "Interactive requests are disabled for evaluation",
            }})
        return at, message

    def rpc(self, method, params, deadline):
        self.sequence += 1
        request_id = self.sequence
        self.send({"id": request_id, "method": method, "params": params})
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


def collect_child(server, parent, timeout, setup_deadline):
    """Accept exactly one native child and one completed final reply, never JSON-looking prose."""
    child = turn = started = completed = None
    usage = None
    finals = []
    timed_out = False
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
                         "params": {"threadId": child, "turnId": turn}})
            timed_out = True
            continue
        params = message.get("params", {})
        method = message.get("method")
        tid = params.get("threadId")
        if method == "turn/started" and tid != parent:
            if child is not None:
                raise ValueError("Expected exactly one fresh subagent turn")
            child, turn, started = tid, params["turn"]["id"], at
        if tid != child or child is None:
            if method == "turn/completed" and tid == parent and started is None:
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
        "response_text": finals[0] if error is None else None,
        "error": error, "native_error": native_error, "timed_out": timed_out,
        "stop_admission": bool(native_error and re.search(
            r"usage.?limit|quota|rate.?limit|unauthorized|permission.?denied|authentication|credit",
            json.dumps(native_error), re.I)),
        "child_interrupt_requests": int(timed_out), "child_followups": 0,
    }


def request(method, html, source_url, fixture_url, *, timeout, home, native_options,
            schema=None, prompt=None):
    """One cold dispatcher per call, with a true fork_turns=none child; no extraction code."""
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
    task = (PROMPT + " " + source_scope.INSTRUCTIONS
            + "\nURL: " + url + "\nQuery: " + (prompt or "")
            + "\nSchema: " + json_dumps(schema, ensure_ascii=False))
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
    with tempfile.TemporaryDirectory(prefix="webstone-codex-") as cwd:
        server = AppServer(cli, config, cwd)
        receipt = None
        source_records = []
        parent = None
        try:
            deadline = total_started + SETUP_SECONDS
            server.rpc("initialize", {"clientInfo": {"name": "webstone", "version": "1"},
                                      "capabilities": {"experimentalApi": True}}, deadline)
            server.send({"method": "initialized", "params": {}})
            parent_thread = server.rpc("thread/start", {
                "cwd": cwd, "model": model, "approvalPolicy": "never",
                "sandbox": "workspace-write",
            }, deadline)["thread"]
            parent = parent_thread["id"]
            dispatcher = (
                "Spawn exactly one new subagent named extract_case with fork_turns=\"none\", "
                f"model={json.dumps(model)}, reasoning_effort={json.dumps(effort)}. "
                "Pass the following task verbatim. Do not solve it, modify its answer, "
                "send follow-up messages or spawn other agents. Wait for the child; "
                "the controller captures its final reply.\n\n" + task
            )
            parent_turn = server.rpc("turn/start", {
                "threadId": parent, "cwd": cwd, "effort": "high",
                "input": [{"type": "text", "text": dispatcher}],
                "sandboxPolicy": {"type": "workspaceWrite", "writableRoots": [cwd],
                                  "networkAccess": True},
            }, deadline)["turn"]["id"]
            receipt = collect_child(server, parent, timeout, deadline)
            # The child is already finished. Never send its JSON or a saved acknowledgement back.
            server.send({"id": "stop-dispatcher", "method": "turn/interrupt",
                         "params": {"threadId": parent, "turnId": parent_turn}})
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
            with Path(parent_thread["path"]).open(encoding="utf-8") as stream:
                calls = [json.loads(line) for line in stream if line.strip()]
            calls = [row["payload"] for row in calls if row.get("type") == "response_item"
                     and row["payload"].get("type", "").endswith("_call")]
            spawns = [json.loads(call["arguments"]) for call in calls
                      if call.get("name") == "spawn_agent"]
            if (len(spawns) != 1 or spawns[0].get("message") != task
                    or any(call.get("name") not in {"spawn_agent", "wait_agent"} for call in calls)
                    or any(args.get("fork_turns") != "none" or args.get("model") != model
                           or args.get("reasoning_effort") != effort for args in spawns)):
                raise ValueError("Dispatcher violated the fresh native subagent contract")
            starts = [e["message"]["params"]["threadId"] for e in server.events
                      if e["direction"] == "server"
                      and e["message"].get("method") == "turn/started"
                      and e["message"]["params"]["threadId"] != parent]
            if starts != [receipt["child_id"]]:
                raise ValueError("Expected exactly one child throughout receipt collection")
            receipt["dispatch_spawns"] = [
                {key: value for key, value in args.items() if key != "message"} for args in spawns
            ]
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
        except Exception as error:
            receipt = receipt or {"error": str(error), "elapsed_seconds": None,
                                  "response_text": None, "child_usage": None}
            receipt["error"] = str(error)
            # Preserve observed child usage even when the transport cannot confirm completion.
            starts = [e["message"]["params"]["threadId"] for e in server.events
                      if e["direction"] == "server"
                      and e["message"].get("method") == "turn/started"
                      and e["message"]["params"]["threadId"] != parent]
            if starts and receipt["child_usage"] is None:
                updates = [e["message"]["params"]["tokenUsage"] for e in server.events
                           if e["direction"] == "server"
                           and e["message"].get("method") == "thread/tokenUsage/updated"
                           and e["message"]["params"]["threadId"] == starts[0]]
                receipt["child_usage"] = updates[-1] if updates else None
                receipt["usage_complete"] = False
            receipt["stop_admission"] = True
        finally:
            stderr = server.close()
            if server.cleanup_error:
                receipt["error"] = server.cleanup_error
                receipt["stop_admission"] = True
        finished = time.monotonic()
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
                         "protocol": server.events, "stderr": stderr},
    }
