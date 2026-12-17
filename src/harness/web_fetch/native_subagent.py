"""Capture and inspect Codex native subagent deliveries without fetching.

The capture functions retain the execution boundary used by the frozen native
single-fetch run (source SHA256
 d6d198f453bb02ab43413b67355e3885047d63eebfac189103da14865b8abfdb).
Native collaboration tools dispatch the agents; this module never starts a CLI
conversation or substitutes a thread for a clean subagent.
"""

import base64
import hashlib
import json
import math
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path

# Loaded execution-side so children do not transcribe capture infrastructure.
CAPTURE_SCRIPT = r"""const shellQuote = s => "'" + s.replaceAll("'", "'\\''") + "'";
async function checkedCommand(cmd) {
  let result = await tools.exec_command({cmd, workdir:executionRoot, max_output_tokens:2000});
  let output = result.output || "";
  while (result.session_id) {
    result = await tools.write_stdin({session_id:result.session_id,max_output_tokens:2000});
    output += result.output || "";
  }
  result = {...result, output};
  if (result.exit_code !== 0) throw new Error("Capture command failed: " + result.output);
  return result;
}
async function prepareCapture(directory, toolName, args) {
  const code = 'const fs=require("node:fs");const d=process.argv[1];'
    + 'fs.writeFileSync(d+"/.raw-response.partial","",{flag:"wx"});'
    + 'fs.writeFileSync(d+"/events.jsonl",process.argv[2]+"\\n",{flag:"wx"});';
  const event = JSON.stringify({
    sequence:1,tool:toolName,parameters:args,time:new Date().toISOString()
  });
  await checkedCommand("node -e " + shellQuote(code) + " "
    + shellQuote(directory) + " " + shellQuote(event));
}
async function persistCapture(nativeReturn, directory, fetchMs) {
  const serialized = JSON.stringify(nativeReturn);
  if (typeof serialized !== "string") throw new Error("Native return is not JSON-serializable");
  for (let offset=0; offset<serialized.length;) {
    let end=Math.min(offset+16384,serialized.length);
    if(end<serialized.length) {
      const last=serialized.charCodeAt(end-1);
      if(last>=0xD800 && last<=0xDBFF) end--;
    }
    await checkedCommand("printf %s " + shellQuote(serialized.slice(offset,end))
      + " >> " + shellQuote(directory+"/.raw-response.partial"));
    offset=end;
  }
  const receipt = await checkedCommand(
    "uv run --frozen --no-cache --no-sync python -m harness.web_fetch.native_subagent "
    + "--save-native-response "
    + shellQuote(directory) + " --receipt-summary" + (fetchMs === null ? "" : " --fetch-ms " + String(fetchMs)));
  notify(receipt.output);
}
async function captureNative(directory, toolName, args, acquireOrValue) {
  await prepareCapture(directory, toolName, args);
  let nativeReturn = acquireOrValue, fetchMs = null;
  if (typeof acquireOrValue === "function") {
    const started = Date.now();
    try { nativeReturn = await acquireOrValue(); }
    catch (error) { nativeReturn = {fetch_error: String(error)}; }
    fetchMs = Date.now() - started;
  }
  await persistCapture(nativeReturn, directory, fetchMs);
}
"""



def project_native_delivery(value):
    """Select saved native answer bytes offline, without assuming an open route.

    Only recognized web-tool framing is removed. Plain retained deliveries and
    command output stay text; request/diagnostic fields are never answer fields.
    JSON-stringified web returns are a transport representation, not empty text.
    """
    from harness.web_fetch.models import ProviderResult

    def web_text(text):
        return ("Source: open(" in text.split("\nL", 1)[0]
                and "Total lines:" in text.split("\nL", 1)[0])

    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except ValueError:
            decoded = None
        if isinstance(decoded, str) and web_text(decoded):
            value = decoded

    texts, files, failed = [], [], False
    if isinstance(value, str):
        texts.append(value)
    elif isinstance(value, dict):
        failed = bool(value.get("isError") or value.get("fetch_error")
                      or value.get("exit_code") not in (None, 0))
        if isinstance(value.get("output"), str):
            texts.append(value["output"])
        for block in value.get("content", []):
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                texts.append(block["text"])
            else:
                resource = block.get("resource") if block.get("type") == "resource" else block
                if isinstance(resource, dict):
                    encoded = (resource.get("blob") if block.get("type") == "resource"
                               else resource.get("data"))
                    if isinstance(encoded, str):
                        files.append({"data": base64.b64decode(encoded, validate=True)})
                    elif block.get("type") == "resource" and isinstance(resource.get("text"), str):
                        texts.append(resource["text"])
    projected = []
    for text in texts:
        if web_text(text):
            text = "\n".join(re.findall(r"^L\d+(?:@P\d+(?:-\d+)?)?: ?(.*)$", text, re.M))
            text = re.sub(r"【\d+†([^】]*)】", lambda match: match[1].split("†")[0], text)
            text = re.sub(r"\[Button: ([^\]]*)\]", r"\1", text)
        elif (text.startswith(("Internal Error", "Failed to fetch"))
              and "Source: open(" in text):
            failed = True
            text = ""
        projected.append(text)
    content = "\n".join(projected)
    return ProviderResult(bool((content or files) and not failed), content, files=files)


def capture_event(path, event, **fields):
    row = {"event": event, "timestamp": datetime.now(UTC).isoformat(), **fields}
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def save_native_response(folder, *, fetch_ms=None):
    """Persist one execution-side native return; never fetch or print its body.

    The caller stages JSON.stringify(return_value) in .raw-response.partial.
    This boundary owns decoding, file blocks and the receipt so an agent need
    not implement encoding in the restricted JavaScript orchestration runtime.
    """
    folder = Path(folder).resolve(strict=True)
    staged = folder / ".raw-response.partial"
    if staged.is_symlink() or not staged.is_file():
        raise ValueError("Missing regular staged response")
    if fetch_ms is not None and (not math.isfinite(fetch_ms) or fetch_ms < 0):
        raise ValueError("Invalid fetch duration")
    started = time.monotonic()
    raw = staged.read_bytes()
    value = json.loads(raw)
    texts, files, blocks = [], [], []
    if isinstance(value, str):
        texts.append(value)
        blocks.append({"index": 0, "type": "text", "path": "answer.txt"})
    elif isinstance(value, dict):
        if isinstance(value.get("output"), str):
            texts.append(value["output"])
            blocks.append({"index": 0, "type": "text", "path": "answer.txt", "source": "output"})
        content = value.get("content", [])
        if not isinstance(content, list):
            raise ValueError("Native content must be an ordered list")
        for index, block in enumerate(content):
            if not isinstance(block, dict):
                raise ValueError("Invalid native block")
            entry = {"index": index, "type": block.get("type")}
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                texts.append(block["text"])
                entry["path"] = "answer.txt"
            else:
                resource = block.get("resource") if block.get("type") == "resource" else block
                if isinstance(resource, dict):
                    encoded = (
                        resource.get("blob")
                        if block.get("type") == "resource"
                        else resource.get("data")
                    )
                    if isinstance(encoded, str):
                        name = f"block-{index:04d}.bin"
                        files.append((name, base64.b64decode(encoded, validate=True)))
                        entry["path"] = name
                    elif block.get("type") == "resource" and isinstance(resource.get("text"), str):
                        name = f"block-{index:04d}.txt"
                        files.append((name, resource["text"].encode("utf-8")))
                        entry["path"] = name
            blocks.append(entry)
    else:
        raise ValueError("Unsupported native response envelope")

    # Claim only saving, not fetching. A second network action is still governed
    # by the declared collection policy; do not advertise this as a fetch guard.
    with (folder / ".native-save-claimed").open("xb"):
        pass
    artifacts = []
    outputs = [("raw-response.json", raw), ("answer.txt", "\n".join(texts).encode("utf-8")), *files]
    for name, body in outputs:
        with (folder / name).open("xb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        artifacts.append(
            {"path": name, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
        )
    receipt = {
        "status": "saved",
        "saved_at": datetime.now(UTC).isoformat(),
        "path": "answer.txt",
        "artifacts": artifacts,
        "blocks": blocks,
        "fetch_ms": fetch_ms,
        "save_ms": round((time.monotonic() - started) * 1000, 3),
    }
    temporary = folder / ".receipt.partial"
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.link(temporary, folder / "receipt.json")
    temporary.unlink()
    staged.unlink()
    return receipt


def dispatch_checks(arguments, *, task_name, message, model, reasoning_effort):
    """Compare a retained spawn_agent call with its frozen dispatch contract."""
    actual = arguments.get("message")
    encrypted = isinstance(actual, str) and actual.startswith("gAAAAA")
    return {
        "task_name_matches": arguments.get("task_name") == task_name,
        "fork_turns_none": arguments.get("fork_turns") == "none",
        "model_matches": arguments.get("model") == model,
        "effort_matches": arguments.get("reasoning_effort") == reasoning_effort,
        "exact_prompt_matches": None if encrypted else actual == message,
    }


def assess_protocol(calls):
    """Project the namespace-aware audit used by the native multiple-fetch run.

    Return API attempts and inventory probes separately. This inspects retained
    tool calls, not physical HTTP requests or arbitrary shell program behavior.
    """
    violations, probes = [], []
    for row in calls:
        payload = row.get("payload", row)
        name, namespace = payload.get("name", ""), payload.get("namespace", "")
        argument = payload.get("arguments", payload.get("input", ""))
        source = argument if isinstance(argument, str) else json.dumps(argument)
        item = {"call_id": payload.get("call_id"), "name": name, "namespace": namespace}
        if namespace == "mcp__cua_repl" or "cua_repl" in name:
            try:
                args = json.loads(source)
            except (ValueError, TypeError):
                args = {}
            code = args.get("code", "") if isinstance(args, dict) else ""
            if isinstance(code, str) and re.fullmatch(
                r"\s*(?:(?:let|const)\s+\w+\s*=\s*)?await\s+cua\.getState\(\s*\)\s*;?\s*",
                code,
            ):
                probes.append({**item, "type": "browser_inventory_probe", "code": code})
            else:
                violations.append({**item, "type": "browser_control_api_attempt", "code": code})
        elif re.search(r"tools\.mcp__cua_repl\w*\s*\(", source):
            violations.append({**item, "type": "nested_browser_control_api_attempt"})
        if re.search(r"tools\.mcp__lexmount__lexmount_fetch\s*\(", source) or name in {
            "lexmount_fetch",
            "mcp__lexmount__lexmount_fetch",
        }:
            violations.append({**item, "type": "lexmount_tool_attempt"})
    return violations, probes


def audit_single_open(events, url):
    """Verify the two retained open routes without double counting extensions.

    Shell commands and other tool routes need separate inspection. The result
    counts native open invocations rather than redirects or transport retries.
    """
    items = [
        event["payload"]["item"]
        for event in events
        if event.get("type") == "event_msg"
        and event.get("payload", {}).get("type") == "item_completed"
    ]
    mcps = [item for item in items if item.get("type") == "McpToolCall"]
    extensions = [
        item
        for item in items
        if item.get("type") == "Extension" and item.get("kind") == "web.search"
    ]
    expected = {"type": "openPage", "url": url}
    if mcps:
        if len(mcps) != 1:
            raise ValueError("Expected exactly one MCP invocation")
        call = mcps[0]
        args = call.get("arguments", {})
        if (
            call.get("server") != "codex_apps"
            or call.get("tool") != "search_service.web_run"
            or not isinstance(args, dict)
            or args.get("open") != [{"ref_id": url}]
            or set(args) - {"open", "response_length"}
        ):
            raise ValueError("Unexpected single-fetch route or arguments")
        # A same-URL extension may be another standalone open. Only an
        # explicit parent association establishes that it belongs to this MCP.
        if extensions and (
            not call.get("id") or any(item.get("parent_id") != call["id"] for item in extensions)
        ):
            raise ValueError("Ambiguous mixed MCP and native open events")
        route = "codex_apps.search_service.web_run"
    else:
        if len(extensions) != 1:
            raise ValueError("Expected exactly one native open")
        route = "web.open"
    if any(item.get("action") != expected for item in extensions):
        raise ValueError("Unexpected native web action")
    return {
        "route": route,
        "invocation_count": 1,
        "nested_extension_events": len(extensions) if mcps else 0,
    }


def trace_telemetry(events):
    """Project tool wall times and the terminal cumulative token receipt."""
    calls, outputs, usage = [], {}, None
    for line, event in enumerate(events, 1):
        payload = event.get("payload", {})
        kind = payload.get("type")
        if event.get("type") == "event_msg" and kind == "token_count":
            info = payload.get("info") or {}
            if info.get("total_token_usage") is not None:
                usage = info["total_token_usage"]
        if event.get("type") != "response_item":
            continue
        if kind in {"function_call_output", "custom_tool_call_output"}:
            outputs[payload.get("call_id")] = event["timestamp"]
        elif kind in {"function_call", "custom_tool_call"}:
            argument = payload.get("arguments", payload.get("input"))
            encoded = (
                argument if isinstance(argument, str) else json.dumps(argument, sort_keys=True)
            )
            calls.append(
                {
                    "source_line": line,
                    "timestamp": event["timestamp"],
                    "namespace": payload.get("namespace", ""),
                    "name": payload.get("name"),
                    "call_id": payload.get("call_id"),
                    "parameters_present": argument is not None,
                    "parameters_sha256": hashlib.sha256(encoded.encode()).hexdigest(),
                }
            )
    for call in calls:
        end = outputs.get(call["call_id"])
        call["response_timestamp"] = end
        call["wall_ms"] = (
            (
                datetime.fromisoformat(end.replace("Z", "+00:00"))
                - datetime.fromisoformat(call["timestamp"].replace("Z", "+00:00"))
            ).total_seconds()
            * 1000
            if end
            else None
        )
    return {"tool_calls": calls, "terminal_usage": usage, "physical_http_request_count": None}


def delivery_timing(*, started_at, saved_at=None, ended_at=None):
    """Keep delivery latency separate from terminal/cleanup latency.

    saved_at must come from a retained execution-side save receipt, never file
    mtime or a parent poll. Missing delivery is unavailable, even on termination.
    This does not estimate or subtract tokens from the actual usage receipt.
    """

    def timestamp(value):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("Timing timestamps require a timezone")
        return parsed

    start = timestamp(started_at)
    saved = timestamp(saved_at) if saved_at else None
    end = timestamp(ended_at) if ended_at else None
    if (saved and saved < start) or (end and end < start) or (saved and end and saved > end):
        raise ValueError("Inconsistent delivery lifecycle timestamps")
    return {
        "delivery_ms": (saved - start).total_seconds() * 1000 if saved else None,
        "terminal_ms": (end - start).total_seconds() * 1000 if end else None,
        "post_delivery_ms": (end - saved).total_seconds() * 1000 if saved and end else None,
    }


def _verified_bytes(path, expected):
    if any(p.is_symlink() for p in (path, *path.parents)) or not path.is_file():
        raise ValueError("Unsafe or missing native evidence")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Native evidence hash mismatch")
    return raw


def native_dispatch(profile, *, slot, url, directory):
    """Build only the arguments visible to one child, never the case record."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", slot):
        raise ValueError("Invalid dispatch slot")
    if type(profile["max_failure_retries"]) is not int or profile["max_failure_retries"] != 0:
        raise ValueError("Native dispatch requires a zero-retry plan")
    budget = profile["fetch_budget"]
    if budget is not None and (type(budget) is not int or budget != 1):
        raise ValueError("Expected one acquisition or an unlimited budget")
    for key in ("model", "reasoning_effort", "prompt_template", "delivery_label"):
        if not isinstance(profile[key], str) or not profile[key].strip():
            raise ValueError("Missing frozen dispatch field")
    mode = profile["delivery_mode"]
    if mode not in {"capture", "file"}:
        raise ValueError("Expected capture or file delivery")
    target = directory if mode == "capture" else directory / "answer.txt"
    message = (
        profile["prompt_template"]
        + "\nURL: "
        + url
        + "\n"
        + profile["delivery_label"]
        + ": "
        + str(target)
    )
    if mode == "capture":
        message += (
            "\nRead the capture instructions in "
            + str(directory / "capture-procedure.txt")
            + ". End immediately after saving. Do not wait for interruption."
        )
    return dict(
        task_name=slot,
        fork_turns="none",
        model=profile["model"],
        reasoning_effort=profile["reasoning_effort"],
        message=message,
    )


def _reserve(directory, profile, digest):
    """Serialize the reservation only. Unfinished children retain their slots."""
    import fcntl

    root = directory.parent.parent
    terminals = root / "terminals"
    if terminals.is_symlink():
        raise ValueError("Unsafe terminal directory")
    directory.parent.mkdir(exist_ok=True)
    with open(root / ".native-profile", "a+", encoding="ascii", opener=_open_local) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        lock.seek(0)
        prior = lock.read()
        if prior and prior != digest:
            raise ValueError("A new native profile needs a fresh run directory")
        if not prior:
            lock.write(digest)
            lock.flush()
            os.fsync(lock.fileno())
        if directory.exists():
            raise FileExistsError("Reconcile the existing reservation before resuming")
        active = 0
        for slot in directory.parent.iterdir():
            terminal = terminals / (slot.name + ".json")
            if not terminal.exists():
                active += 1
                continue
            if terminal.is_symlink() or not terminal.is_file():
                raise ValueError("Unsafe terminal receipt")
            proof = json.loads(terminal.read_bytes())
            if (
                proof["slot"] != slot.name
                or not proof["ended_at"]
                or proof["terminal_state"]
                not in {"completed", "failed", "interrupted", "cancelled"}
            ):
                raise ValueError("Unfinished native child")
        if active >= profile["max_in_flight"]:
            raise ValueError("Native dispatch capacity exhausted")
        directory.mkdir(mode=0o700)
        if profile["delivery_mode"] == "capture":
            with (directory / "capture-procedure.txt").open("x", encoding="utf-8") as stream:
                stream.write(
                    "Follow the acquisition budget in the task. Choose the fetch tool yourself. "
                    "Do not use Lexmount tools, read references or inspect other tasks. "
                    "Never repeat a failed or partial capture. "
                    "Use the following helper in functions.exec and await "
                    "captureNative(directory, toolName, args, () => chosenTool(args)). "
                    "Save the untouched return without printing the body. End after the receipt.\n"
                    + "const executionRoot = "
                    + json.dumps(str(Path(__file__).resolve().parents[3]))
                    + ";\nconst directory = "
                    + json.dumps(str(directory))
                    + ";\n"
                    + CAPTURE_SCRIPT
                )


def _open_local(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW, 0o600)


def _saved_delivery(directory, receipt_hash):
    receipt = json.loads(_verified_bytes(directory / "receipt.json", receipt_hash))
    if receipt["status"] != "saved" or receipt["path"] != "answer.txt":
        raise ValueError("Invalid delivery receipt")
    artifacts = {}
    for item in receipt["artifacts"]:
        name = item["path"]
        if name in artifacts or not re.fullmatch(
            r"raw-response\.json|answer\.txt|block-\d+\.(?:bin|txt)", name
        ):
            raise ValueError("Invalid delivery artifact")
        artifacts[name] = _verified_bytes(directory / name, item["sha256"])
    if "answer.txt" not in artifacts or not receipt["saved_at"]:
        raise ValueError("Incomplete delivery receipt")
    # Project only the envelope selected at final save, never intermediate responses.
    return project_native_delivery(json.loads(artifacts["raw-response.json"])), receipt["saved_at"]


def score_delivery(case, profile, dispatch, directory, proof, reference_root):
    """Score one terminal delivery using the parent's frozen acquisition audit."""
    from lexbench_webfetch.metrics import task_measured, task_passed
    from lexbench_webfetch.scoring import load_list_reference, score_attempt

    if proof["case_id"] != case.id or proof["slot"] != dispatch["task_name"]:
        raise ValueError("Wrong native delivery slot")
    checks = dispatch_checks(
        proof["spawn"],
        **{key: dispatch[key] for key in ("task_name", "message", "model", "reasoning_effort")},
    )
    if False in checks.values():
        raise ValueError("Dispatch differs from frozen task")
    events = [
        json.loads(line)
        for line in _verified_bytes(directory / "rollout.jsonl", proof["trace_sha256"]).splitlines()
        if line.strip()
    ]
    meta = [e["payload"] for e in events if e["type"] == "session_meta"]
    if (
        len(meta) != 1
        or not proof["child_id"]
        or meta[0]["id"] != proof["child_id"]
        or not meta[0].get("source", {}).get("subagent")
    ):
        raise ValueError("Unverified child identity")
    violations, _ = assess_protocol(
        [
            e
            for e in events
            if e["type"] == "response_item"
            and e["payload"]["type"] in ("function_call", "custom_tool_call")
        ]
    )
    if violations:
        raise ValueError("Disallowed acquisition route")
    spawn = meta[0]["source"]["subagent"]["thread_spawn"]
    if (
        spawn.get("depth") != 1
        or spawn.get("agent_path") != "/root/" + proof["slot"]
        or not proof["parent_id"]
        or spawn.get("parent_thread_id") != proof["parent_id"]
    ):
        raise ValueError("Wrong native parent or child task")
    contexts = [e["payload"] for e in events if e["type"] == "turn_context"]
    if not contexts or any(
        c.get("model") != profile["model"]
        or c.get("effort", c.get("reasoning_effort")) != profile["reasoning_effort"]
        for c in contexts
    ):
        raise ValueError("Unexpected native child configuration")
    count = proof["acquisitions"]
    if (
        type(count) is not int
        or count < 0
        or (profile["fetch_budget"] is not None and count > profile["fetch_budget"])
    ):
        raise ValueError("Unverified or exceeded acquisition budget")
    if profile["fetch_budget"] == 1:
        opens = [
            e
            for e in events
            if e.get("type") == "event_msg"
            and e.get("payload", {}).get("type") == "item_completed"
            and (e["payload"].get("item", {}).get("action") or {}).get("type") == "openPage"
        ]
        if len(opens) > count:
            raise ValueError("Native trace exceeds declared acquisitions")
    if not proof["ended_at"]:
        raise ValueError("Missing terminal time")
    saved = None
    raw = b""
    files = []
    valid = False
    capture = profile["delivery_mode"] == "capture"
    if capture and proof.get("answer_sha256") is not None:
        raise ValueError("Unexpected direct answer for native capture")
    if not capture and proof["receipt_sha256"] is not None:
        raise ValueError("Unexpected capture receipt for direct delivery")
    if capture and proof["receipt_sha256"] is not None:
        delivery, saved = _saved_delivery(directory, proof["receipt_sha256"])
        raw = delivery.content.encode()
        files = [f["data"] for f in delivery.files]
        valid = delivery.ok
    elif not capture and proof["answer_sha256"] is not None:
        raw = _verified_bytes(directory / "answer.txt", proof["answer_sha256"])
        if case.task_kind == "file":
            files = [raw]
        valid = True
    elif any(
        (directory / name).exists() or (directory / name).is_symlink()
        for name in ("receipt.json", "answer.txt", "raw-response.json")
    ):
        raise ValueError("Unbound delivery receipt")
    timing = delivery_timing(
        started_at=proof["started_at"], saved_at=saved, ended_at=proof["ended_at"]
    )
    budget_ms = profile["timeout_seconds"] * 1000
    overrun = timing["terminal_ms"] > budget_ms
    ok = bool(valid and proof["terminal_state"] == "completed" and not overrun)
    metrics = score_attempt(
        case,
        raw,
        ok=ok,
        delivered_files=files or None,
        previous_metrics={"deadline_overrun": overrun, "deadline_budget_ms": budget_ms},
        content_scope="full",
        scoring_scope="full",
        list_reference=load_list_reference(case, reference_root),
    )
    return dict(
        case_id=case.id,
        ok=ok,
        metrics=metrics,
        dispatch_checks=checks,
        timing=timing,
        cli_version=meta[0].get("cli_version"),
        delivery_mode=profile["delivery_mode"],
        child_id=proof["child_id"],
        acquisitions=count,
        trace_sha256=proof["trace_sha256"],
        **trace_telemetry(events),
        passed=task_passed(ok, metrics, case.task_kind),
        measured=task_measured(metrics, case.task_kind),
    )


def _native_task(args):
    from harness.benchmark_execution import validate_capacity
    from harness.web_fetch.config import load_dataset
    from lexbench_webfetch.scoring import SCORING_SOURCE_SHA256

    profile = json.loads(_verified_bytes(args.profile, args.profile_sha256))
    validate_capacity(profile["max_in_flight"], "max_in_flight")
    if profile["scoring_source_sha256"] != SCORING_SOURCE_SHA256:
        raise ValueError("Native scoring source differs from the frozen profile")
    if type(profile["timeout_seconds"]) is not int or profile["timeout_seconds"] <= 0:
        raise ValueError("Invalid native deadline")
    dataset = args.profile.parent / "dataset.json"
    _verified_bytes(dataset, profile["dataset_sha256"])
    _, cases = load_dataset(dataset, content_scope="full", scoring_scope="full")
    case = next((c for c in cases if c.id == args.case_id), None)
    if case is None:
        raise ValueError("Case outside the frozen dataset")
    slot = hashlib.sha256((args.profile_sha256 + case.id).encode()).hexdigest()
    directory = args.profile.absolute().parent / "deliveries" / slot
    if any(p.is_symlink() for p in (directory, *directory.parents)):
        raise ValueError("Unsafe delivery directory")
    dispatch = native_dispatch(profile, slot=slot, url=case.url, directory=directory)
    if args.preview_dispatch:
        return dispatch
    if args.prepare_dispatch:
        _reserve(directory, profile, args.profile_sha256)
        return dispatch
    terminal = args.profile.parent / "terminals" / (slot + ".json")
    proof = json.loads(_verified_bytes(terminal, args.score_delivery))
    from harness.web_fetch.reference_inputs import input_tree

    root = input_tree(dataset, "list-references").parent
    return score_delivery(case, profile, dispatch, directory, proof, root)


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description="Save a staged native return without fetching")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--save-native-response", type=Path)
    action.add_argument("--capture-script", action="store_true")
    action.add_argument("--preview-dispatch", action="store_true")
    action.add_argument("--prepare-dispatch", action="store_true")
    action.add_argument("--score-delivery", metavar="TERMINAL_SHA256")
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--profile-sha256")
    parser.add_argument("--case-id")
    parser.add_argument("--fetch-ms", type=float)
    parser.add_argument("--receipt-summary", action="store_true")
    args = parser.parse_args(argv)
    if args.preview_dispatch or args.prepare_dispatch or args.score_delivery is not None:
        if not (args.profile and args.profile_sha256 and args.case_id):
            parser.error("Native tasks require --profile, --profile-sha256 and --case-id")
        print(json.dumps(_native_task(args), ensure_ascii=False))
    elif args.capture_script:
        print(CAPTURE_SCRIPT)
    else:
        receipt = save_native_response(args.save_native_response, fetch_ms=args.fetch_ms)
        if args.receipt_summary:
            receipt = {key: receipt[key] for key in ('status', 'path', 'saved_at')}
            receipt['receipt_sha256'] = hashlib.sha256(
                (args.save_native_response / 'receipt.json').read_bytes()).hexdigest()
        print(json.dumps(receipt))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
