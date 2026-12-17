"""Offline capture and raw-trajectory controls for native fetch experiments."""

import base64
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from harness.web_fetch.native_subagent import (
    CAPTURE_SCRIPT,
    assess_protocol,
    audit_single_open,
    delivery_timing,
    dispatch_checks,
    main,
    save_native_response,
    trace_telemetry,
)
from harness.web_fetch.report_usage import token_usage


@pytest.mark.skipif(shutil.which("node") is None, reason="Native capture transfer uses Node")
@pytest.mark.parametrize("retained", [False, True])
@pytest.mark.parametrize("body_kind", ["unicode", "shell_escaping"])
@pytest.mark.parametrize("delayed", [False, True])
def test_documented_capture_transfer_preserves_shell_literals_and_split_unicode(tmp_path, retained, body_kind, delayed):
    guide = Path("src/harness/web_fetch/NATIVE_SUBAGENT.md").read_text(encoding="utf-8")
    capture, = (block.split("```", 1)[0] for block in guide.split("```javascript\n")[1:]
                if "--capture-script" in block.split("```", 1)[0])
    directory = tmp_path / "case with spaces"
    directory.mkdir()
    body = "x" * 32767 + "😀\n'$() `literal` 中文" if body_kind == "unicode" else "'" * 40000
    script = r"""
const fs = require('node:fs'), vm = require('node:vm'), cp = require('node:child_process');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
let pending;
const tools = {exec_command: async ({cmd,workdir}) => {
  if(cmd.endsWith(' --capture-script'))
    return input.delayed ? (pending=input.helper, {session_id:17,output:''}) : {exit_code:0,output:input.helper};
  if(cmd.startsWith(
    'uv run --frozen --no-cache --no-sync python -m harness.web_fetch.native_subagent '))
    return input.delayed ? (pending='ipt', {session_id:17,output:'rece'}) : {exit_code:0,output:'receipt'};
  if(Buffer.byteLength(cmd,'utf8')>=131072) throw Error('Linux per-argument limit exceeded');
  const output=cp.execSync(cmd,{cwd:workdir,encoding:'utf8'});
  return input.delayed ? (pending=output, {session_id:17,output:''}) : {exit_code:0,output};
}, write_stdin: async ({session_id}) => {
  if(session_id!==17) throw Error('Unexpected session');
  return {exit_code:0,output:pending};
}};
const receipts = [];
const context = {tools, notify:value=>receipts.push(value), executionRoot:input.directory, input};
vm.runInNewContext(`
(async()=>{
${input.capture}
  await captureNative(input.directory,'fixture_fetch',{url:'https://example.test/'},
    input.retained ? input.body : () => Promise.resolve(input.body));
})()`, context).then(()=>process.stdout.write(JSON.stringify(receipts)))
  .catch(e=>{console.error(e);process.exitCode=1;});
"""
    completed = subprocess.run(
        ["node", "-e", script],
        input=json.dumps(
            {
                "capture": capture,
                "helper": CAPTURE_SCRIPT,
                "retained": retained,
                "delayed": delayed,
                "directory": str(directory),
                "body": body,
            }
        ),
        text=True,
        check=True,
        capture_output=True,
        timeout=15,
    )
    assert json.loads(completed.stdout) == ["receipt"]
    assert body not in completed.stdout
    save_native_response(directory, fetch_ms=12.5)
    assert (directory / "answer.txt").read_text(encoding="utf-8") == body
    event = json.loads((directory / "events.jsonl").read_text(encoding="utf-8"))
    assert event["tool"] == "fixture_fetch"
    assert event["parameters"] == {"url": "https://example.test/"}


def test_capture_keeps_native_text_order_binary_and_raw_envelope(tmp_path, capsys):
    raw = json.dumps(
        {
            "content": [
                {"type": "text", "text": "first\n"},
                {"type": "resource", "resource": {"text": "resource text"}},
                {"type": "image", "data": base64.b64encode(b"\x00\xff").decode()},
                {"type": "text", "text": "last"},
            ]
        },
        ensure_ascii=False,
    ).encode()
    (tmp_path / ".raw-response.partial").write_bytes(raw)
    assert main(["--save-native-response", str(tmp_path), "--fetch-ms", "12.5"]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["fetch_ms"] == 12.5
    assert receipt["saved_at"]
    assert (tmp_path / "raw-response.json").read_bytes() == raw
    assert (tmp_path / "answer.txt").read_bytes() == b"first\n\nlast"
    assert (tmp_path / "block-0001.txt").read_text(encoding="utf-8") == "resource text"
    assert (tmp_path / "block-0002.bin").read_bytes() == b"\x00\xff"
    for item in receipt["artifacts"]:
        body = (tmp_path / item["path"]).read_bytes()
        assert (len(body), hashlib.sha256(body).hexdigest()) == (item["bytes"], item["sha256"])
    assert json.loads((tmp_path / "receipt.json").read_text(encoding="utf-8")) == receipt
    (tmp_path / ".raw-response.partial").write_bytes(raw)
    with pytest.raises(FileExistsError):
        save_native_response(tmp_path)


@pytest.mark.parametrize(
    "value,answer",
    [
        ("plain", "plain"),
        ({"output": "tool output"}, "tool output"),
        ({"fetch_error": "timeout"}, ""),
    ],
)
def test_capture_preserves_tool_failures_and_supported_envelopes(tmp_path, value, answer):
    (tmp_path / ".raw-response.partial").write_text(json.dumps(value), encoding="utf-8")
    save_native_response(tmp_path)
    assert (tmp_path / "answer.txt").read_text(encoding="utf-8") == answer
    assert json.loads((tmp_path / "raw-response.json").read_text(encoding="utf-8")) == value


def test_capture_rejects_symlink_and_invalid_duration_before_claim(tmp_path):
    target = tmp_path / "target"
    target.write_text('"saved"', encoding="utf-8")
    staged = tmp_path / ".raw-response.partial"
    staged.symlink_to(target)
    with pytest.raises(ValueError, match="regular staged"):
        save_native_response(tmp_path)
    staged.unlink()
    staged.write_text('"saved"', encoding="utf-8")
    with pytest.raises(ValueError, match="duration"):
        save_native_response(tmp_path, fetch_ms=float("nan"))
    assert not (tmp_path / ".native-save-claimed").exists()


def test_dispatch_rejects_history_inheritance_and_preserves_unknown_plaintext():
    expected = dict(
        task_name="case", message="exact prompt", model="fixture-model", reasoning_effort="medium"
    )
    args = {**expected, "fork_turns": "none"}
    assert all(dispatch_checks(args, **expected).values())
    assert dispatch_checks({**args, "fork_turns": "all"}, **expected)["fork_turns_none"] is False
    assert (
        dispatch_checks({**args, "message": "changed"}, **expected)["exact_prompt_matches"] is False
    )
    assert (
        dispatch_checks({**args, "message": "gAAAAAencrypted"}, **expected)["exact_prompt_matches"]
        is None
    )


@pytest.mark.parametrize(
    "call,violations,probes",
    [
        (
            {
                "name": "js",
                "namespace": "mcp__cua_repl",
                "arguments": json.dumps({"code": "await cua.getState();"}),
            },
            0,
            1,
        ),
        (
            {
                "name": "js",
                "namespace": "mcp__cua_repl",
                "arguments": json.dumps(
                    {"code": "await cua.createBrowserTab('iab', 'https://example.test');"}
                ),
            },
            1,
            0,
        ),
        (
            {
                "name": "mcp__cua_repl__js",
                "arguments": json.dumps({"code": "await cua.getState();"}),
            },
            0,
            1,
        ),
        ({"name": "exec", "input": "await tools.mcp__cua_repl__js({code:'click()'});"}, 1, 0),
        (
            {
                "name": "exec",
                "input": "await tools.web__run({open:[{ref_id:'https://example.test'}]});",
            },
            0,
            0,
        ),
        ({"name": "exec", "input": "text(ALL_TOOLS.filter(x=>/browser/.test(x.name)));"}, 0, 0),
        ({"name": "lexmount_fetch", "namespace": "mcp__lexmount", "arguments": "{}"}, 1, 0),
        ({"name": "mcp__lexmount__lexmount_fetch", "arguments": "{}"}, 1, 0),
    ],
)
def test_namespace_aware_protocol_controls(call, violations, probes):
    actual, inventory = assess_protocol([{"payload": call}])
    assert (len(actual), len(inventory)) == (violations, probes)


def completed(item):
    return {"type": "event_msg", "payload": {"type": "item_completed", "item": item}}


def test_single_open_does_not_double_count_nested_native_action():
    url = "https://example.test/"
    native = completed(
        {
            "type": "Extension",
            "kind": "web.search",
            "parent_id": "mcp-1",
            "action": {"type": "openPage", "url": url},
        }
    )
    mcp = completed(
        {
            "type": "McpToolCall",
            "id": "mcp-1",
            "server": "codex_apps",
            "tool": "search_service.web_run",
            "arguments": {"open": [{"ref_id": url}], "response_length": "long"},
        }
    )
    assert audit_single_open([native], url)["route"] == "web.open"
    assert audit_single_open([mcp, native], url) == {
        "route": "codex_apps.search_service.web_run",
        "invocation_count": 1,
        "nested_extension_events": 1,
    }
    standalone = completed({**native["payload"]["item"], "parent_id": None})
    for events in ([mcp, mcp], [], [native, native], [mcp, standalone], [mcp, native, standalone]):
        with pytest.raises(ValueError):
            audit_single_open(events, url)
    with pytest.raises(ValueError):
        audit_single_open([mcp, native], "https://other.test/")


def test_terminal_usage_is_last_cumulative_receipt_and_cache_is_not_added_twice():
    usage = {
        "input_tokens": 100,
        "cached_input_tokens": 80,
        "output_tokens": 10,
        "total_tokens": 110,
    }

    def token(value):
        return {
            "type": "event_msg",
            "payload": {"type": "token_count", "info": {"total_token_usage": value}},
        }

    def event(timestamp, kind, **fields):
        return {
            "timestamp": timestamp,
            "type": "response_item",
            "payload": {"type": kind, **fields},
        }

    events = [
        token({**usage, "total_tokens": 50}),
        event("2026-01-01T00:00:00Z", "function_call", name="exec", call_id="a", arguments="{}"),
        event("2026-01-01T00:00:01Z", "function_call_output", call_id="a"),
        event("2026-01-01T00:00:02Z", "custom_tool_call", name="exec", call_id="b", input="x"),
        token(usage),
    ]
    telemetry = trace_telemetry(events)
    assert telemetry["terminal_usage"] == usage
    assert [call["wall_ms"] for call in telemetry["tool_calls"]] == [1000, None]
    assert telemetry["physical_http_request_count"] is None
    totals = token_usage([{"provider": "native", "provider_metadata": telemetry}])[0]
    assert (
        totals["total_tokens"],
        totals["cached_input_tokens"],
        totals["uncached_input_tokens"],
    ) == (110, 80, 20)
    assert trace_telemetry([])["terminal_usage"] is None


def test_delivery_timing_excludes_parent_cleanup_and_keeps_missing_unavailable():
    assert delivery_timing(
        started_at="2026-01-01T00:00:00Z",
        saved_at="2026-01-01T00:00:02Z",
        ended_at="2026-01-01T00:04:02Z",
    ) == {"delivery_ms": 2000, "terminal_ms": 242000, "post_delivery_ms": 240000}
    assert delivery_timing(started_at="2026-01-01T00:00:00Z", ended_at="2026-01-01T00:04:02Z") == {
        "delivery_ms": None,
        "terminal_ms": 242000,
        "post_delivery_ms": None,
    }
    with pytest.raises(ValueError, match="Inconsistent"):
        delivery_timing(started_at="2026-01-01T00:00:02Z", saved_at="2026-01-01T00:00:01Z")
    with pytest.raises(ValueError, match="timezone"):
        delivery_timing(started_at="2026-01-01T00:00:00")


def test_capture_loader_cli_returns_the_shared_source_without_fetching(capsys):
    assert main(["--capture-script"]) == 0
    assert capsys.readouterr().out == CAPTURE_SCRIPT + "\n"


@pytest.mark.parametrize("identifier", [
    "native-delivery-serialized-web-text",
    "native-delivery-plain-text",
    "native-delivery-request-metadata-is-not-text",
    "native-delivery-error-cannot-pass",
])
def test_saved_native_delivery_projection_through_public_scorer(identifier):
    from harness.web_fetch.native_subagent import project_native_delivery
    from lexbench_webfetch.metrics import task_passed
    from lexbench_webfetch.scoring import score_attempt

    controls = json.loads(Path("src/harness/benchmarks/scoring-regressions.json").read_text(encoding="utf-8"))
    row = next(row for row in controls["cases"] if row["id"] == identifier)
    result = project_native_delivery(row["native_delivery"])
    assert result.content == row["artifact"]
    assert result.ok == row["ok"]
    metrics = score_attempt(row["case"], result.content.encode(), ok=result.ok)
    assert task_passed(result.ok, metrics, "body") == row["expected_task_pass"]


@pytest.mark.parametrize("value", [
    '"ordinary quoted text"',
    '{"result":"a JSON document, not a response envelope"}',
    "L0: this is ordinary source text, without native tool framing",
    {"output": "<p>command-delivered HTML</p>", "exit_code": 0},
])
def test_saved_native_delivery_retains_plain_and_command_text(value):
    from harness.web_fetch.native_subagent import project_native_delivery

    result = project_native_delivery(value)
    assert result.content == (value["output"] if isinstance(value, dict) else value)
    assert result.ok


@pytest.mark.skipif(shutil.which('node') is None, reason='Capture transfer uses Node')
def test_multiblock_capture_keeps_full_receipt_on_disk_and_emits_bounded_summary(tmp_path):
    directory=tmp_path/'capture';directory.mkdir()
    body={'content':[{'type':'image','data':'AA=='} for _ in range(180)]}
    program=r"""
const cp=require('node:child_process'),fs=require('node:fs'),vm=require('node:vm');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
const receipts=[];
const tools={exec_command:async({cmd,workdir,max_output_tokens})=>{
  const output=cp.execSync(cmd,{cwd:workdir,encoding:'utf8'});
  return {exit_code:0,output:output.length>max_output_tokens*4
    ? output.slice(0,max_output_tokens*4)+'[truncated]' : output};
}};
vm.runInNewContext(`(async()=>{${input.helper}
await captureNative(input.directory,'arbitrary_native_tool',{},input.body);
})()`,{tools,notify:r=>receipts.push(r),executionRoot:input.root,input})
.then(()=>process.stdout.write(JSON.stringify(receipts)))
.catch(e=>{console.error(e);process.exitCode=1;});
"""
    result=subprocess.run(['node','-e',program],input=json.dumps({'helper':CAPTURE_SCRIPT,
        'directory':str(directory),'root':str(Path.cwd()),'body':body}),
        text=True,capture_output=True,check=True,timeout=30)
    messages=json.loads(result.stdout)
    assert len(messages)==1 and len(messages[0])<512
    summary=json.loads(messages[0])
    full=(directory/'receipt.json').read_bytes()
    assert len(full)>8000
    assert summary['receipt_sha256']==hashlib.sha256(full).hexdigest()
    receipt=json.loads(full)
    assert len(receipt['blocks'])==180 and len(receipt['artifacts'])==182
    assert all((directory/item['path']).is_file() for item in receipt['artifacts'])
    assert set(summary)=={'status','path','saved_at','receipt_sha256'}


@pytest.mark.parametrize("budget,count", [(1, 1), (None, 3)])
def test_dispatch_and_final_delivery(tmp_path, capsys, budget, count):
    from lexbench_webfetch.scoring import SCORING_SOURCE_SHA256

    scope = {
        "requirements": {
            "task_prompt": "Return the original text.",
            "required_patterns": [{"id": "saved", "pattern": "private-marker"}],
        },
        "evidence": {"scope": "synthetic", "source_sha256": "a" * 64},
    }
    dataset = tmp_path / "dataset.json"
    dataset.write_text(
        json.dumps(
            {
                "tool": "web_fetch",
                "cases": [
                    {
                        "id": "sample",
                        "name": "Sample",
                        "url": "https://example.test/",
                        "category": "web",
                        "expected_any": ["private-marker"],
                        "content_scopes": {"version": 1, "main": scope, "full": scope},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    profile = tmp_path / "profile.json"

    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    profile.write_text(
        json.dumps(
            dict(
                model="model",
                reasoning_effort="medium",
                fetch_budget=budget,
                max_failure_retries=0,
                timeout_seconds=300,
                dataset_sha256=digest(dataset),
                prompt_template="Frozen task",
                delivery_label="Save to",
                max_in_flight=2,
                delivery_mode="capture" if budget else "file",
                scoring_source_sha256=SCORING_SOURCE_SHA256,
            )
        ),
        encoding="utf-8",
    )
    args = ["--profile", str(profile), "--profile-sha256", digest(profile), "--case-id", "sample"]
    frozen = profile.read_bytes()
    changed = {**json.loads(frozen), "scoring_source_sha256": "0" * 64}
    profile.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(ValueError, match="scoring source"):
        main(
            [
                "--profile",
                str(profile),
                "--profile-sha256",
                digest(profile),
                "--case-id",
                "sample",
                "--prepare-dispatch",
            ]
        )
    profile.write_bytes(frozen)
    main([*args, "--preview-dispatch"])
    expected = json.loads(capsys.readouterr().out)
    assert not (tmp_path / "deliveries").exists()
    main([*args, "--prepare-dispatch"])
    spawn = json.loads(capsys.readouterr().out)
    assert spawn == expected
    assert spawn["fork_turns"] == "none" and "private-marker" not in spawn["message"]
    with pytest.raises(FileExistsError):
        main([*args, "--prepare-dispatch"])
    folder = tmp_path / "deliveries" / spawn["task_name"]
    if budget:
        assert "Save to: " + str(folder) + "\n" in spawn["message"]
        script = (folder / "capture-procedure.txt").read_text(encoding="utf-8")
        assert "captureNative" in script and "setTimeout" not in script
        (folder / ".raw-response.partial").write_text('"private-marker"', encoding="utf-8")
        stamp = save_native_response(folder)["saved_at"]
        binding = {"receipt_sha256": digest(folder / "receipt.json")}
    else:
        assert spawn["message"].endswith(str(folder / "answer.txt"))
        (folder / "answer.txt").write_bytes(b"private-marker")
        stamp = "2026-01-01T12:00:00Z"
        binding = {"receipt_sha256": None, "answer_sha256": digest(folder / "answer.txt")}
    trace = folder / "rollout.jsonl"
    trace.write_text(
        json.dumps(
            {
                "type": "session_meta",
                "payload": {
                    "id": "child",
                    "cli_version": "observed",
                    "source": {
                        "subagent": {
                            "thread_spawn": {
                                "depth": 1,
                                "parent_thread_id": "parent",
                                "agent_path": "/root/" + spawn["task_name"],
                            }
                        }
                    },
                },
            }
        )
        + "\n"
        + json.dumps({"type": "turn_context", "payload": {"model": "model", "effort": "medium"}}),
        encoding="utf-8",
    )
    terminal = tmp_path / "terminals" / (spawn["task_name"] + ".json")
    terminal.parent.mkdir()
    proof = dict(
        slot=spawn["task_name"],
        spawn=spawn,
        child_id="child",
        case_id="sample",
        trace_sha256=digest(trace),
        parent_id="parent",
        **binding,
        terminal_state="completed",
        acquisitions=count,
        started_at=stamp,
        ended_at=stamp,
    )
    terminal.write_text(json.dumps(proof), encoding="utf-8")
    main([*args, "--score-delivery", digest(terminal)])
    scored = json.loads(capsys.readouterr().out)
    assert scored["passed"] and scored["cli_version"] == "observed"
    other = {**proof, "parent_id": "unrelated"}
    terminal.write_text(json.dumps(other), encoding="utf-8")
    with pytest.raises(ValueError, match="parent"):
        main([*args, "--score-delivery", digest(terminal)])
    terminal.write_text(json.dumps(proof), encoding="utf-8")
    if not budget:
        late = {**proof, "ended_at": "2026-01-01T12:05:01Z"}
        terminal.write_text(json.dumps(late), encoding="utf-8")
        main([*args, "--score-delivery", digest(terminal)])
        assert not json.loads(capsys.readouterr().out)["ok"]
        terminal.write_text(json.dumps(proof), encoding="utf-8")
    if budget == 1:
        terminal.write_text(json.dumps({**proof, "acquisitions": 2}), encoding="utf-8")
        with pytest.raises(ValueError, match="acquisition budget"):
            main([*args, "--score-delivery", digest(terminal)])
        terminal.write_text(json.dumps(proof), encoding="utf-8")
    (folder / "answer.txt").write_bytes(b"modified")
    with pytest.raises(ValueError, match="hash mismatch"):
        main([*args, "--score-delivery", digest(terminal)])
    proof["spawn"]["fork_turns"] = "all"
    terminal.write_text(json.dumps(proof), encoding="utf-8")
    with pytest.raises(ValueError, match="Dispatch"):
        main([*args, "--score-delivery", digest(terminal)])


def test_native_capacity_and_frozen_resume(tmp_path, capsys):
    from lexbench_webfetch.scoring import SCORING_SOURCE_SHA256

    scope = {
        "requirements": {
            "task_prompt": "Fetch",
            "required_patterns": [{"id": "body", "pattern": "text"}],
        },
        "evidence": {"scope": "synthetic", "source_sha256": "a" * 64},
    }
    dataset = tmp_path / "dataset.json"
    dataset.write_text(
        json.dumps(
            {
                "tool": "web_fetch",
                "cases": [
                    {
                        "id": key,
                        "name": key,
                        "url": "https://example.test/" + key,
                        "category": "web",
                        "expected_any": ["text"],
                        "content_scopes": {"version": 1, "main": scope, "full": scope},
                    }
                    for key in ("one", "two", "three")
                ],
            }
        ),
        encoding="utf-8",
    )
    profile = tmp_path / "profile.json"
    plan = dict(
        model="model",
        reasoning_effort="medium",
        fetch_budget=None,
        max_failure_retries=0,
        timeout_seconds=300,
        max_in_flight=2,
        dataset_sha256=hashlib.sha256(dataset.read_bytes()).hexdigest(),
        scoring_source_sha256=SCORING_SOURCE_SHA256,
        delivery_mode="file",
        prompt_template="Fetch",
        delivery_label="Output",
    )

    def reserve(key):
        profile.write_text(json.dumps(plan), encoding="utf-8")
        main(
            [
                "--prepare-dispatch",
                "--profile",
                str(profile),
                "--profile-sha256",
                hashlib.sha256(profile.read_bytes()).hexdigest(),
                "--case-id",
                key,
            ]
        )
        return json.loads(capsys.readouterr().out)["task_name"]

    first = reserve("one")
    assert first != reserve("two")
    with pytest.raises(ValueError, match="capacity"):
        reserve("three")
    terminal = tmp_path / "terminals" / (first + ".json")
    terminal.parent.mkdir()
    terminal.write_text(
        json.dumps(dict(slot=first, ended_at="2026-01-01T12:00:00Z", terminal_state="interrupted")),
        encoding="utf-8",
    )
    plan["model"] = "changed"
    with pytest.raises(ValueError, match="fresh run"):
        reserve("three")
    plan["model"] = "model"
    assert first != reserve("three")
