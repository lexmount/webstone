"""Native subagent delivery boundaries through a real stdio protocol transport."""

import hashlib
import json
import os
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest

from harness.web_extract import codex, pipeline

FAKE = r'''
import json, os, sys, time, base64
from pathlib import Path
scenario = os.getenv("WEBSTONE_FAKE_SCENARIO", "completed")
model = "gpt-6-luna"
task = None
child = "child"
number = 0
resumed = False
def send(m):
 print(json.dumps(m), flush=True)
def event(method, **params):
 send({"method":method,"params":params})
for line in sys.stdin:
 m=json.loads(line); method=m.get("method"); p=m.get("params",{})
 if method=="initialize": result={}
 elif method in {"thread/start", "thread/resume"}:
  resumed = method == "thread/resume"
  target=Path.cwd()/"parent.jsonl"
  args={"fork_turns":"all" if scenario=="inherited" else "none",
        "model":model,"reasoning_effort":"low","message":"synthetic"}
  call={"type":"response_item","payload":{
   "type":"function_call","name":"spawn_agent","arguments":json.dumps(args)}}
  if scenario != "lazy-parent-log": target.write_text("")
  result={"thread":{"id":"parent","path":str(target)}}
 elif method=="turn/start":
  number += 1
  child = ("child-resumed-" + str(number) if resumed
           else "child" if number == 1 else "child-" + str(number))
  task=p["input"][0]["text"].split("\n\n",1)[1]
  args["message"]=task+(" changed" if scenario=="wrong-task" else "")
  if scenario=="opaque-task": args["message"]=base64.urlsafe_b64encode(b"\x80"+b"\0"*72).decode()
  call["payload"]["arguments"]=json.dumps(args)
  with (Path.cwd()/"parent.jsonl").open("a") as f: f.write(json.dumps(call)+"\n")
  if scenario=="two-spawns":
   with (Path.cwd()/"parent.jsonl").open("a") as f: f.write(json.dumps(call)+"\n")
  event("turn/started",threadId=child,turn={"id":"child-turn"})
  event("thread/tokenUsage/updated",threadId="parent",tokenUsage={"total":{"totalTokens":99999}})
  event("thread/tokenUsage/updated",threadId=child,tokenUsage={"total":{"totalTokens":123}})
  event("item/completed",threadId=child,turnId="child-turn",item={"type":"agentMessage","phase":"commentary","text":'{"wrong":1}'})
  if scenario == "stashed-overdue": time.sleep(.08)
  if scenario != "timeout":
   text='not JSON' if scenario=="invalid" else '{"value":"ok"}'
   if scenario=="nonfinite": text='{"value":NaN}'
   if scenario=="precise": text='{"value":1.0000000000000001}'
   event("item/completed",threadId=child,turnId="child-turn",item={"type":"agentMessage","phase":"final_answer","text":text})
   if scenario=="duplicate":
    event("item/completed",threadId=child,turnId="child-turn",item={"type":"agentMessage","phase":"final_answer","text":text})
   status="failed" if scenario=="failed" else "completed"
   event("turn/completed",threadId=child,turn={"id":"child-turn","status":status,"durationMs":7})
  if scenario == "stashed-timely": time.sleep(.08)
  result={"turn":{"id":"parent-turn" if number == 1 else "parent-turn-" + str(number)}}
 elif method=="turn/interrupt":
  if p["threadId"]=="parent":
   event("turn/completed",threadId="parent",turn={"id":p["turnId"],"status":"interrupted"})
  if p["threadId"]==child:
   event("turn/completed",threadId=child,turn={"id":"child-turn","status":"interrupted"})
  result={}
 elif method=="thread/read":
  target=Path.cwd()/"child.jsonl"
  parent="wrong-parent" if scenario=="wrong-parent" else "parent"
  meta={"source":{"subagent":{"thread_spawn":{"parent_thread_id":parent,"depth":1}}}}
  context={"model":model,"effort":"high" if scenario=="wrong-effort" else "low"}
  records=[{"type":"session_meta","payload":meta}, {"type":"turn_context","payload":context}]
  url=task.split("\nURL: ",1)[1].split("\n",1)[0]
  records.extend([
   {"type":"response_item","payload":{"type":"custom_tool_call",
    "name":"exec","call_id":"read-target"}},
   {"type":"event_msg","payload":{"type":"item_completed","item":{
    "kind":"web.search","action":{"type":"openPage","url":url},
    "results":[{"url":url,"ref_id":"page"}]}}},
   {"type":"response_item","payload":{"type":"custom_tool_call_output",
    "call_id":"read-target",
    "output":[{"text":"\ue200cite\ue202page\ue201\nL0: actual synthetic target page"}]}}
  ])
  if scenario=="outside":
   records.append({"type":"event_msg","payload":{"type":"item_completed","item":{
    "kind":"web.search","action":{"type":"openPage","url":"https://other.example/article"},
    "results":[{"url":"https://other.example/article"}]}}})
  if scenario=="late-child":
   event("turn/started",threadId="second-child",turn={"id":"second-turn"})
  ledger={"thread_id":child,"response_id":"response-1", "usage":{
   "total_tokens":124 if scenario=="bad-ledger" else 123}}
  records.append({"type":"token_usage_record","payload":ledger})
  target.write_text("".join(json.dumps(r)+"\n" for r in records))
  result={"thread":{"path":str(target)}}
 else:
  if "id" not in m: continue
  result={}
 send({"id":m["id"],"result":result})
'''


@pytest.fixture
def native_cli(tmp_path, monkeypatch):
    cli = tmp_path / "codex"
    cli.write_text(f"#!{sys.executable}\n" + FAKE, encoding="utf-8")
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + ":" + os.environ["PATH"])
    return {"runtime_identity": {"version": "synthetic", "cli_sha256": hashlib.sha256(
        cli.read_bytes()).hexdigest()}}


def call(options, timeout=1, collection_context=None):
    return pipeline.provider_call(
        "codex-subagent-json", "DO NOT SEND THIS HTML", "https://source.example", "https://source.example",
        schema={"type": "object", "properties": {"value": {"type": "string"}}},
        prompt="shared instruction", task_prompt="original query", native_options=options,
        timeout=timeout, collection_context=collection_context,
    )


def test_native_final_is_captured_once_without_child_followup(native_cli):
    row = call(native_cli)
    assert row["error"] is None
    assert row["response_text"] == '{"value":"ok"}'
    assert row["provider_usage"]["total"]["totalTokens"] == 123
    assert len(row["codex"]["model_usage_records"]) == 1
    assert row["elapsed_seconds"] < row["codex"]["operation_seconds"]
    assert row["codex"]["native_source"]["subagent"]["thread_spawn"]["depth"] == 1
    assert "description" not in row["request"]["schema"]["properties"]["value"]
    assert "Query: original query" in row["request"]["subagent_prompt"]
    messages = [e["message"] for e in row["codex"]["protocol"] if e["direction"] == "client"]
    assert not any("DO NOT SEND THIS HTML" in json.dumps(m) for m in messages)
    assert [m["method"] for m in messages if m.get("params", {}).get("threadId") == "child"] == [
        "thread/read", "thread/archive"]
    from harness.web_extract.queries import scored_prediction
    assert scored_prediction({"method": "codex-subagent-json", **row}, {}) == {"value": "ok"}


@pytest.mark.parametrize("scenario", [
    "duplicate", "failed", "wrong-parent", "wrong-effort", "bad-ledger", "inherited",
    "wrong-task", "two-spawns", "late-child",
])
def test_incomplete_or_unverified_delivery_cannot_be_scored(native_cli, monkeypatch, scenario):
    monkeypatch.setenv("WEBSTONE_FAKE_SCENARIO", scenario)
    row = call(native_cli)
    assert row["state"] == "call_error"
    assert row["response"] is None
    assert "response_text" not in row
    assert row["execution_blocked"] == (scenario not in {"failed", "duplicate"})


def test_invalid_json_is_retained_without_repair(native_cli, monkeypatch):
    monkeypatch.setenv("WEBSTONE_FAKE_SCENARIO", "invalid")
    row = call(native_cli)
    assert row["response_text"] == "not JSON"
    assert row["response"] is None
    assert row["codex"]["final_message_count"] == 1


def test_timeout_only_interrupts_unfinished_child(native_cli, monkeypatch):
    monkeypatch.setenv("WEBSTONE_FAKE_SCENARIO", "timeout")
    row = call(native_cli, timeout=0.05)
    assert row["codex"]["timed_out"]
    assert row["codex"]["child_interrupt_requests"] == 1
    assert row["provider_usage"]["total"]["totalTokens"] == 123
    assert row["elapsed_seconds"] >= 0.05
    assert "response_text" not in row


def test_cli_identity_drift_fails_before_launch(native_cli):
    native_cli["runtime_identity"]["cli_sha256"] = "0" * 64
    with patch.object(codex, "AppServer") as launch, pytest.raises(ValueError, match="identity"):
        call(native_cli)
    launch.assert_not_called()


def test_registered_transport_sources_are_verified_offline(tmp_path):
    hashes = pipeline.method_sources(["codex-subagent-json"])
    target = tmp_path / "execution/codex.py"
    target.parent.mkdir()
    for name in hashes:
        (target.parent / name).write_bytes(Path(codex.__file__).with_name(name).read_bytes())
    contract = {"method_sources": hashes}
    pipeline.verify_execution_snapshot(tmp_path, contract)
    target.write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="method source"):
        pipeline.verify_execution_snapshot(tmp_path, contract)


@pytest.mark.parametrize("cleanup_failed", [False, True])
def test_existing_query_pipeline_plans_resumes_and_scores_codex(
    tmp_path, monkeypatch, native_cli, cleanup_failed,
):
    from harness.web_extract import queries
    from harness.web_extract.certification import create_plan, run
    from tests.web_extract.test_queries import catalog

    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value["pages"] = value["pages"][:1]
    value["input_mode"] = "live"
    pipeline.save_json(source, value)
    home = tmp_path / "home"
    queries.prepare(home, source, unit="query", live_recheck=True)
    monkeypatch.setattr(pipeline, "load_runtime_env", lambda: None)
    plan = tmp_path / "plan.json"
    create_plan(home, ["codex-subagent-json"], plan,
                native_options={"codex-subagent-json": native_cli})
    target = tmp_path / "measured"
    if cleanup_failed:
        close = codex.AppServer.close

        def unconfirmed_cleanup(server):
            stderr = close(server)
            server.cleanup_error = "Synthetic cleanup uncertainty"
            return stderr

        monkeypatch.setattr(codex.AppServer, "close", unconfirmed_cleanup)
        with pytest.raises(RuntimeError, match="cleanup is unresolved"):
            run(home, plan, "codex-subagent-json", target)
        saved = list((target / "calls").glob("*.json"))
        assert len(saved) == 2  # Both answers precede the one collection cleanup.
        row = pipeline.read_json(saved[0])
        assert not (target / "scores.json").exists()
        assert row["provider_usage"]["total"]["totalTokens"] == 123
        assert row["response"] == {"value": "ok"}
        journal = target / "collection-sessions.jsonl"
        altered = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
        altered[-1]["cleanup_error"] = None
        journal.write_text("".join(json.dumps(r) + "\n" for r in altered), encoding="utf-8")
        with patch.object(codex, "AppServer") as launch:
            with pytest.raises(ValueError, match="session evidence changed"):
                run(home, plan, "codex-subagent-json", target)
        launch.assert_not_called()
        return
    with patch.object(codex, "AppServer", wraps=codex.AppServer) as launch:
        run(home, plan, "codex-subagent-json", target)
    assert launch.call_count == 1
    contract, rows = pipeline.load_run(target)
    assert contract["method_sources"] == pipeline.method_sources(["codex-subagent-json"])
    assert contract["extraction_instruction_delivery"] == "standalone-query-and-schema/1"
    assert len(rows) == 2
    assert len({r["codex"]["parent_id"] for r in rows}) == 1
    assert len({r["codex"]["child_id"] for r in rows}) == 2
    dispatches = [next(e["message"]["params"]["input"][0]["text"]
                       for e in r["codex"]["protocol"] if e["direction"] == "client"
                       and e["message"].get("method") == "turn/start") for r in rows]
    assert "named extract_case_1 " in dispatches[0]
    assert "named extract_case_2 " in dispatches[1]
    assert len({r["codex"]["session_id"] for r in rows}) == 1
    assert all(len(r["codex"]["dispatch_spawns"]) == 1 for r in rows)
    assert contract["execution_policy"]["backend"] == "thread"
    sessions = pipeline.collection_sessions(target)
    assert len(sessions) == 1 and sessions[0]["calls"] == 2
    assert (pipeline.read_json(target / "manifest.json")["collection_sessions_sha256"]
            == pipeline.digest((target / "collection-sessions.jsonl").read_bytes()))
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    for row in rows:
        assert row["request"]["standalone_prompt"] == truth[row["case_id"]]["query"]
        assert row["provider_usage"]["total"]["totalTokens"] == 123
    assert (target / "scores.json").is_file()
    assert pipeline.read_json(target / "scores.json")["scores"]["codex-subagent-json"][
        "query_accuracy"]["rate"] == 0  # A valid but wrong answer is not repaired.
    with patch.object(codex, "AppServer") as launch:
        run(home, plan, "codex-subagent-json", target)
    launch.assert_not_called()


@pytest.mark.parametrize("answer", [{}, {"success": False, "value": "valid answer"}])
def test_raw_answer_fields_are_not_interpreted_as_transport_flags(answer):
    assert pipeline.normalize("codex-subagent-json", answer, preserve_native_types=True) == answer


def test_instruction_channel_metadata_handles_mixed_methods():
    assert pipeline.instruction_delivery(["firecrawl-json"]) == pipeline.RECORD_INSTRUCTION_DELIVERY
    assert pipeline.instruction_delivery(["codex-subagent-json", "firecrawl-json"]) == {
        "codex-subagent-json": "standalone-query-and-schema/1",
        "firecrawl-json": pipeline.RECORD_INSTRUCTION_DELIVERY,
    }


def test_native_schema_and_answer_reuse_exact_decimal_encoding(native_cli, monkeypatch):
    monkeypatch.setenv("WEBSTONE_FAKE_SCENARIO", "precise")
    exact = Decimal("1.0000000000000001")
    row = pipeline.provider_call(
        "codex-subagent-json", "", "https://source.example", "https://source.example",
        schema={"type": "object", "properties": {"value": {"const": exact}}},
        task_prompt="Extract the number", native_options=native_cli,
    )
    assert row["error"] is None
    assert '"const": 1.0000000000000001' in row["request"]["subagent_prompt"]
    assert row["response"]["value"] == exact


def test_nonfinite_answer_remains_checkpointable(native_cli, monkeypatch):
    monkeypatch.setenv("WEBSTONE_FAKE_SCENARIO", "nonfinite")
    row = call(native_cli)
    assert row["response"] is None and row["response_text"] == '{"value":NaN}'
    pipeline.json_dumps(row)


def test_source_scope_keeps_answer_and_requires_review_without_a_tool_ban(native_cli, monkeypatch):
    from harness.web_extract.source_scope import require_verified

    ordinary = call(native_cli)
    assert ordinary["source_check"]["status"] == "verified"
    require_verified([ordinary])
    monkeypatch.setenv("WEBSTONE_FAKE_SCENARIO", "outside")
    other = call(native_cli)
    assert other["response"] == ordinary["response"]
    assert other["state"] == "response_received"
    assert other["source_check"]["status"] == "review_required"
    with pytest.raises(ValueError, match="source review required"):
        require_verified([other])


@pytest.mark.usefixtures("stubbed_serial_collection")
def test_pending_source_review_cannot_write_scores_and_review_resume_makes_no_new_call(
    tmp_path, monkeypatch, native_cli,
):
    from harness.web_extract import queries, source_scope
    from harness.web_extract.certification import create_plan, run
    from tests.web_extract.test_queries import catalog

    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value["pages"] = value["pages"][:1]
    value["input_mode"] = "live"
    pipeline.save_json(source, value)
    home = tmp_path / "home"
    queries.prepare(home, source, unit="query", live_recheck=True)
    monkeypatch.setattr(pipeline, "load_runtime_env", lambda: None)
    monkeypatch.setenv("WEBSTONE_FAKE_SCENARIO", "outside")
    plan = tmp_path / "plan.json"
    create_plan(home, ["codex-subagent-json"], plan,
                native_options={"codex-subagent-json": native_cli})
    target = tmp_path / "measured"
    with pytest.raises(ValueError, match="source review required"):
        run(home, plan, "codex-subagent-json", target)
    paths = list((target / "calls").glob("*.json"))
    assert len(paths) == 2 and not (target / "scores.json").exists()
    original = {p: p.read_bytes() for p in paths}
    evidence = tmp_path / "independent.html"
    evidence.write_text("Independent synthetic target evidence", encoding="utf-8")
    review = tmp_path / "source-review.json"
    pipeline.save_json(review, {"schema": "webextract.source-review/1", "reviews": [{
        "call_sha256": source_scope.review_identity(pipeline.read_json(p)),
        "decision": "target-supported", "reviewer": "Independent synthetic reviewer",
        "reason": "The additional document was irrelevant; target evidence was checked",
        "evidence": [{"path": evidence.name, "sha256": pipeline.digest(evidence.read_bytes())}],
    } for p in paths]})
    with patch.object(codex, "AppServer") as launch:
        run(home, plan, "codex-subagent-json", target, source_review=review)
    launch.assert_not_called()
    assert all(p.read_bytes() == raw for p, raw in original.items())
    scores = pipeline.read_json(target / "scores.json")
    assert scores["scores"]["codex-subagent-json"]["query_accuracy"]["rate"] == 0
    assert scores["source_review"]["sha256"] == pipeline.digest(review.read_bytes())


    # Completed resumes must revalidate the same authority without another child.
    original_review, original_source = review.read_bytes(), evidence.read_bytes()
    alternate = tmp_path / "alternate-review.json"
    alternate.write_bytes(original_review)
    with patch.object(codex, "AppServer") as launch:
        with pytest.raises(ValueError, match="authority changed"):
            run(home, plan, "codex-subagent-json", target, source_review=alternate)
        changed = pipeline.read_json(review)
        changed["reviews"][0]["reason"] += " changed"
        pipeline.save_json(review, changed)
        with pytest.raises(ValueError, match="authority changed"):
            run(home, plan, "codex-subagent-json", target, source_review=review)
        review.write_bytes(original_review)
        evidence.write_text("changed evidence", encoding="utf-8")
        with pytest.raises(ValueError, match="evidence changed"):
            run(home, plan, "codex-subagent-json", target, source_review=review)
        evidence.write_bytes(original_source)
        review.unlink()
        with pytest.raises(FileNotFoundError):
            run(home, plan, "codex-subagent-json", target, source_review=review)
    launch.assert_not_called()


def test_importing_the_transport_does_not_require_optional_query_dependencies():
    import subprocess

    script = """
import importlib.abc
import sys
class BlockSchema(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'jsonschema' or fullname.startswith('jsonschema.'):
            raise ImportError('Synthetic missing optional dependency')
sys.meta_path.insert(0, BlockSchema())
from harness.web_extract import codex, pipeline
assert pipeline.METHODS.get('codex-subagent-json').request is codex.request
"""
    subprocess.run([sys.executable, "-c", script], check=True, capture_output=True, text=True)



def test_shared_session_does_not_restart_after_a_dispatch_error(native_cli, monkeypatch):
    monkeypatch.setenv("WEBSTONE_FAKE_SCENARIO", "wrong-task")
    with patch.object(codex, "AppServer", wraps=codex.AppServer) as launch:
        with codex.collection_scope(native_cli) as session:
            assert call(native_cli, collection_context=session)["stop_admission"]
            with pytest.raises(RuntimeError, match="reconciliation"):
                call(native_cli, collection_context=session)
    assert launch.call_count == 1


def test_partial_resume_keeps_dispatcher_and_does_not_repeat_a_saved_case(
    tmp_path, monkeypatch, native_cli,
):
    from harness.web_extract import queries
    from harness.web_extract.certification import create_plan, run
    from tests.web_extract.test_queries import catalog

    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value["pages"] = value["pages"][:1]
    value["input_mode"] = "live"
    pipeline.save_json(source, value)
    home = tmp_path / "home"
    queries.prepare(home, source, unit="query", live_recheck=True)
    monkeypatch.setattr(pipeline, "load_runtime_env", lambda: None)
    plan, target = tmp_path / "plan.json", tmp_path / "measured"
    create_plan(home, ["codex-subagent-json"], plan,
                native_options={"codex-subagent-json": native_cli})
    original = pipeline.run_jobs

    def pause_after_commit(jobs, execute, commit, policy, **kwargs):
        def pause(job, row, error):
            commit(job, row, error)
            raise RuntimeError("Synthetic stop after a durable case")
        return original(jobs, execute, pause, policy, **kwargs)

    with patch.object(pipeline, "run_jobs", pause_after_commit):
        with pytest.raises(RuntimeError, match="Synthetic stop"):
            run(home, plan, "codex-subagent-json", target)
    saved = list((target / "calls").glob("*.json"))
    assert len(saved) == 1
    before = saved[0].read_bytes()
    with patch.object(codex, "AppServer", wraps=codex.AppServer) as launch:
        run(home, plan, "codex-subagent-json", target)
    assert launch.call_count == 1 and saved[0].read_bytes() == before
    _, rows = pipeline.load_run(target)
    assert len(rows) == 2 and all(r["physical_attempt"] == 1 for r in rows)
    assert len({r["codex"]["parent_id"] for r in rows}) == 1
    assert len({r["codex"]["child_id"] for r in rows}) == 2
    receipts = pipeline.collection_sessions(target)
    assert [r["calls"] for r in receipts] == [1, 1]
    starts = [[e["message"]["method"] for e in r["startup_protocol"]
               if e["direction"] == "client"] for r in receipts]
    assert "thread/start" in starts[0] and "thread/resume" in starts[1]
    journal = target / "collection-sessions.jsonl"
    original_bytes = journal.read_bytes()
    receipts[0]["stderr"] = "Changed evidence"
    journal.write_text("".join(json.dumps(r) + "\n" for r in receipts), encoding="utf-8")
    with pytest.raises(ValueError, match="session evidence changed"):
        pipeline.load_run(target)
    journal.write_bytes(original_bytes)
    state = target / "dispatcher.json"
    state.write_text('{"id":"another-parent"}', encoding="utf-8")
    with pytest.raises(ValueError, match="Dispatcher identity changed"):
        pipeline.load_run(target)


@pytest.mark.parametrize("backend, workers", [("process", 1), ("thread", 2)])
def test_shared_session_rejects_incompatible_policy_before_launch(native_cli, backend, workers):
    from types import SimpleNamespace

    policy = SimpleNamespace(backend=backend, max_in_flight=workers)
    with patch.object(codex, "AppServer") as launch:
        with pytest.raises(ValueError, match="serial thread"):
            with codex.collection_scope(native_cli, policy):
                call(native_cli)
    launch.assert_not_called()



def test_standalone_cleanup_failure_keeps_the_confirmed_answer(native_cli, monkeypatch):
    original = codex.AppServer.close

    def uncertain(server):
        stderr = original(server)
        server.cleanup_error = "Synthetic cleanup uncertainty"
        return stderr

    monkeypatch.setattr(codex.AppServer, "close", uncertain)
    row = call(native_cli)
    assert row["response"] == {"value": "ok"} and row["state"] == "response_received"
    assert row["provider_usage"]["total"]["totalTokens"] == 123
    assert row["cleanup_unresolved"] and row["stop_admission"]
    assert row["codex"]["session_cleanup"]["cleanup_error"] == "Synthetic cleanup uncertainty"


def test_archive_failure_keeps_the_confirmed_answer_and_stops_admission(native_cli, monkeypatch):
    original = codex.AppServer.rpc

    def fail_archive(server, method, params, deadline):
        if method == "thread/archive":
            raise TimeoutError("Synthetic archive timeout")
        return original(server, method, params, deadline)

    monkeypatch.setattr(codex.AppServer, "rpc", fail_archive)
    row = call(native_cli)
    assert row["response"] == {"value": "ok"} and row["state"] == "response_received"
    assert row["provider_usage"]["total"]["totalTokens"] == 123
    assert row["cleanup_unresolved"] and row["stop_admission"]
    assert row["codex"]["archive_error"] == "Synthetic archive timeout"



@pytest.mark.parametrize("failure", ["archive", "wrong-task", "wrong-effort"])
def test_contract_failure_is_checkpointed_and_resume_cannot_bypass_it(
    tmp_path, monkeypatch, native_cli, failure,
):
    from harness.web_extract import queries
    from harness.web_extract.certification import create_plan, run
    from tests.web_extract.test_queries import catalog

    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value["pages"] = value["pages"][:1]
    value["input_mode"] = "live"
    pipeline.save_json(source, value)
    home = tmp_path / "home"
    queries.prepare(home, source, unit="query", live_recheck=True)
    monkeypatch.setattr(pipeline, "load_runtime_env", lambda: None)
    plan, target = tmp_path / "plan.json", tmp_path / "measured"
    create_plan(home, ["codex-subagent-json"], plan,
                native_options={"codex-subagent-json": native_cli})
    original = codex.AppServer.rpc

    def fail_archive(server, method, params, deadline):
        if failure == "archive" and method == "thread/archive":
            raise TimeoutError("Synthetic archive timeout")
        return original(server, method, params, deadline)

    if failure != "archive":
        monkeypatch.setenv("WEBSTONE_FAKE_SCENARIO", failure)
    with patch.object(codex.AppServer, "rpc", fail_archive):
        error = "cleanup is unresolved" if failure == "archive" else "Execution validation failed"
        with pytest.raises(RuntimeError, match=error):
            run(home, plan, "codex-subagent-json", target)
    saved = list((target / "calls").glob("*.json"))
    assert len(saved) == 1
    row = pipeline.read_json(saved[0])
    if failure == "archive":
        assert row["response"] == {"value": "ok"} and row["cleanup_unresolved"]
    else:
        assert row["execution_blocked"] and row["codex"]["verification_error"]
    with pytest.raises(ValueError, match="Incomplete execution"):
        codex.source_scope.require_verified([row])
    before = saved[0].read_bytes()
    with patch.object(codex, "AppServer") as launch:
        error = "cleanup is unresolved" if failure == "archive" else "Retained execution is blocked"
        with pytest.raises(RuntimeError, match=error):
            run(home, plan, "codex-subagent-json", target)
    launch.assert_not_called()
    assert saved[0].read_bytes() == before and not (target / "scores.json").exists()



@pytest.mark.parametrize("scenario, late", [("stashed-overdue", True), ("stashed-timely", False)])
def test_stashed_completion_uses_its_actual_event_budget(native_cli, monkeypatch, scenario, late):
    monkeypatch.setenv("WEBSTONE_FAKE_SCENARIO", scenario)
    row = call(native_cli, timeout=.04)
    assert row["codex"]["timed_out"] is late
    assert row["codex"]["child_interrupt_requests"] == 0
    if late:
        assert row["response"] is None
        assert row["codex"]["rejected_final_text"] == '{"value":"ok"}'
    else:
        assert row["response"] == {"value": "ok"}


@pytest.mark.parametrize("error", [
    RuntimeError("interrupt failed"), TimeoutError("parent completion absent"),
])
def test_dispatcher_teardown_uncertainty_keeps_answer_and_usage(native_cli, monkeypatch, error):
    def fail(*args):
        raise error
    monkeypatch.setattr(codex, "stop_dispatcher", fail)
    row = call(native_cli)
    assert row["response"] == {"value": "ok"}
    assert row["provider_usage"]["total"]["totalTokens"] == 123
    assert row["cleanup_unresolved"] and row["stop_admission"]
    assert row["codex"]["dispatcher_cleanup_error"] == str(error)



def test_new_thread_can_materialize_its_log_only_after_turn_start(native_cli, monkeypatch):
    monkeypatch.setenv("WEBSTONE_FAKE_SCENARIO", "lazy-parent-log")
    row = call(native_cli)
    assert row["response"] == {"value": "ok"} and row["error"] is None
    assert len(row["codex"]["dispatch_spawns"]) == 1



def test_native_opaque_task_is_retained_without_claiming_plaintext_equality(
    native_cli, monkeypatch,
):
    monkeypatch.setenv("WEBSTONE_FAKE_SCENARIO", "opaque-task")
    row = call(native_cli)
    assert row["response"] == {"value": "ok"}
    assert row["codex"]["task_delivery"]["status"] == (
        "opaque-native-envelope-not-plaintext-verified")
    assert row["codex"]["dispatch_records"]


def test_dispatcher_and_read_failure_retain_answer_but_block_scoring(native_cli, monkeypatch):
    rpc = codex.AppServer.rpc

    def fail_read(server, method, params, deadline):
        if method == "thread/read":
            raise TimeoutError("no child receipt")
        return rpc(server, method, params, deadline)

    monkeypatch.setattr(codex.AppServer, "rpc", fail_read)
    with patch.object(codex, "stop_dispatcher", side_effect=TimeoutError("no stop")):
        row = call(native_cli)
    assert row["response"] == {"value": "ok"} and row["provider_usage"]
    assert row["execution_blocked"] and row["cleanup_unresolved"] and row["stop_admission"]
    with pytest.raises(ValueError, match="Incomplete execution"):
        codex.source_scope.require_verified([row])


def test_inbox_retains_completion_before_deadline():
    import queue

    server = object.__new__(codex.AppServer)
    server.inbox, server.events, server.stash = queue.Queue(), [], []
    for at, method, extra in [
        (1, "turn/started", {}),
        (2, "item/completed", {"turnId": "t", "item": {
            "type": "agentMessage", "phase": "final_answer", "text": "{}"}}),
        (3, "turn/completed", {"turn": {"id": "t", "status": "completed"}}),
    ]:
        server.inbox.put((at, {"method": method, "params": {
            "threadId": "c", "turn": {"id": "t"}, **extra}}))
    assert not codex.collect_child(server, "p", 4, 5)["timed_out"]


def test_nonreading_server_cannot_block_request_write():
    server = object.__new__(codex.AppServer)
    server.events = []
    reader, writer = os.pipe()
    try:
        os.set_blocking(writer, False)
        with os.fdopen(writer, "wb") as stream:
            server.process = type("Process", (), {"stdin": stream})()
            with pytest.raises(TimeoutError, match="write deadline"):
                server.send({"message": "x" * 2000000}, codex.time.monotonic() + 0.2)
    finally:
        os.close(reader)


def test_natural_json_uses_frozen_prompt_and_compact_schema(native_cli):
    options = {**native_cli, "prompt_mode": "natural-json"}
    row = call(options)
    assert row["error"] is None
    assert row["request"]["subagent_prompt"] == (
        codex.PROMPT + "\nURL: https://source.example\nQuery: original query"
        '\nSchema: {"properties":{"value":{"type":"string"}},"type":"object"}'
    )
    assert row["request"]["native_options"]["prompt_mode"] == "natural-json"
    assert codex.source_scope.INSTRUCTIONS in call(native_cli)["request"]["subagent_prompt"]
    with pytest.raises(ValueError, match="prompt mode"):
        pipeline.validate_native_options("codex-subagent-json", {**options, "prompt_mode": "other"})
