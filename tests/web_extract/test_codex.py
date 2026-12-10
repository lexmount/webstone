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
import json, os, sys
from pathlib import Path
scenario = os.getenv("WEBSTONE_FAKE_SCENARIO", "completed")
model = "gpt-6-luna"
task = None
def send(m):
 print(json.dumps(m), flush=True)
def event(method, **params):
 send({"method":method,"params":params})
for line in sys.stdin:
 m=json.loads(line); method=m.get("method"); p=m.get("params",{})
 if method=="initialize": result={}
 elif method=="thread/start":
  target=Path.cwd()/"parent.jsonl"
  args={"fork_turns":"all" if scenario=="inherited" else "none",
        "model":model,"reasoning_effort":"low","message":"synthetic"}
  call={"type":"response_item","payload":{
   "type":"function_call","name":"spawn_agent","arguments":json.dumps(args)}}
  target.write_text(json.dumps(call)+"\n")
  result={"thread":{"id":"parent","path":str(target)}}
 elif method=="turn/start":
  task=p["input"][0]["text"].split("\n\n",1)[1]
  args["message"]=task+(" changed" if scenario=="wrong-task" else "")
  call["payload"]["arguments"]=json.dumps(args)
  (Path.cwd()/"parent.jsonl").write_text(json.dumps(call)+"\n")
  if scenario=="two-spawns":
   with (Path.cwd()/"parent.jsonl").open("a") as f: f.write(json.dumps(call)+"\n")
  event("turn/started",threadId="child",turn={"id":"child-turn"})
  event("thread/tokenUsage/updated",threadId="parent",tokenUsage={"total":{"totalTokens":99999}})
  event("thread/tokenUsage/updated",threadId="child",tokenUsage={"total":{"totalTokens":123}})
  event("item/completed",threadId="child",turnId="child-turn",item={"type":"agentMessage","phase":"commentary","text":'{"wrong":1}'})
  if scenario != "timeout":
   text='not JSON' if scenario=="invalid" else '{"value":"ok"}'
   if scenario=="nonfinite": text='{"value":NaN}'
   if scenario=="precise": text='{"value":1.0000000000000001}'
   event("item/completed",threadId="child",turnId="child-turn",item={"type":"agentMessage","phase":"final_answer","text":text})
   if scenario=="duplicate":
    event("item/completed",threadId="child",turnId="child-turn",item={"type":"agentMessage","phase":"final_answer","text":text})
   status="failed" if scenario=="failed" else "completed"
   event("turn/completed",threadId="child",turn={"id":"child-turn","status":status,"durationMs":7})
  result={"turn":{"id":"parent-turn"}}
 elif method=="turn/interrupt":
  if p["threadId"]=="child":
   event("turn/completed",threadId="child",turn={"id":"child-turn","status":"interrupted"})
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
  ledger={"thread_id":"child","response_id":"response-1", "usage":{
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


def call(options, timeout=1):
    return pipeline.provider_call(
        "codex-subagent-json", "DO NOT SEND THIS HTML", "https://source.example", "https://source.example",
        schema={"type": "object", "properties": {"value": {"type": "string"}}},
        prompt="shared instruction", task_prompt="original query", native_options=options,
        timeout=timeout,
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
        "thread/read"]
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


@pytest.mark.usefixtures("stubbed_serial_collection")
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
        with pytest.raises(RuntimeError, match="stopped admission"):
            run(home, plan, "codex-subagent-json", target)
        saved = list((target / "calls").glob("*.json"))
        assert len(saved) == 1  # The unfinished matrix must not dispatch the second query.
        row = pipeline.read_json(saved[0])
        assert row["stop_admission"] is True
        assert row["provider_usage"]["total"]["totalTokens"] == 123
        assert row["response"] is None
        return
    run(home, plan, "codex-subagent-json", target)
    contract, rows = pipeline.load_run(target)
    assert contract["method_sources"] == pipeline.method_sources(["codex-subagent-json"])
    assert contract["extraction_instruction_delivery"] == "standalone-query-and-schema/1"
    assert len(rows) == 2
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
