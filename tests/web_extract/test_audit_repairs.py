"""Shared evidence and source boundaries behind the joint extraction audit."""

import base64
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from harness.codex_runtime import parse_extraction
from harness.web_extract import pipeline, queries
from tests.benchmarks.webfetch.test_codex_fetch_modes import trace

REGISTRY = Path(__file__).parents[2] / "src/harness/benchmarks/scoring-regressions.json"
CONTROLS = json.loads(REGISTRY.read_text(encoding="utf-8"))["web_extract"]
GROUPS = (
    "literal-code-whitespace",
    "explicit-output-spans",
    "named-source-records",
    "locale-bound-source",
)


@pytest.mark.parametrize("unit", ["query", "page"])
@pytest.mark.parametrize(
    "control", [c for group in GROUPS for c in CONTROLS[group]], ids=lambda c: c["id"]
)
def test_revision_controls_use_the_public_task_predicate(unit, control):
    query = control["query"]
    prediction = control["prediction"]
    if unit == "page":
        prediction = {query["id"]: prediction}
    truth = {"case": {"task": {"unit": unit, "page_id": "synthetic", "queries": [query]}}}
    result = queries.score(truth, {"case": prediction})
    assert result["requests"][0]["accepted"] is control["expected"]
    assert result["queries"][0]["accepted"] is control["expected"]


@pytest.mark.parametrize("status", [200, 202, 401, 403, 429, 521, None])
@pytest.mark.parametrize("actual", [{"value": "requested text"}, {"value": "wrong text"}])
def test_origin_status_does_not_remove_a_native_answer_or_make_it_pass(status, actual):
    query = {
        "id": "field",
        "schema": {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
            "additionalProperties": False,
        },
        "answer": {"value": "requested text"},
    }
    payload = {"statusCode": status, "content": actual}
    row = {"method": "browserbase-json", "response": payload}
    prediction = queries.scored_prediction(row, {})
    assert prediction == actual
    result = queries.score(
        {"case": {"task": {"unit": "query", "page_id": "page", "queries": [query]}}},
        {"case": prediction},
    )
    assert result["requests"][0]["accepted"] is (actual == query["answer"])
    assert payload["statusCode"] == status


def final_trace(targets):
    events, session = trace(targets)
    session.append(
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "phase": "final_answer",
                "content": [{"type": "output_text", "text": '{"value":"answer"}'}],
            },
        }
    )
    return events, session


@pytest.mark.parametrize("targets", [["url"], ["url", "view0"]])
def test_codex_extract_accepts_only_the_final_json_after_same_page_reads(targets):
    result = parse_extraction("url", *final_trace(targets))
    assert result.ok and json.loads(result.content) == {"value": "answer"}
    assert result.metadata["source_policy"] == "initial-url-and-returned-page-references"


@pytest.mark.parametrize(
    "targets",
    [[], ["url", "https://raw.githubusercontent.com/a/b/main.md"], ["https://other.example/"]],
)
def test_codex_extract_rejects_answers_from_other_sources_even_if_json_matches(targets):
    result = parse_extraction("url", *final_trace(targets))
    assert not result.ok and not result.content


def test_codex_extract_rejects_local_file_or_shell_reads():
    events, session = final_trace(["url"])
    session.append(
        {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "exec_command",
                "arguments": '{"cmd":"cat file"}',
            },
        }
    )
    assert not parse_extraction("url", events, session).ok


def test_codex_route_keeps_dispatch_and_tool_evidence_without_passing_answers(tmp_path):
    executable = tmp_path / "codex"
    executable.write_text("synthetic executable", encoding="utf-8")
    executable.chmod(0o700)
    schema = {"type": "object", "properties": {"value": {"type": "string"}}}
    diagnostics = {"prompt": "actual task", "session": [], "stdout": []}
    result = SimpleNamespace(
        ok=True,
        content='{"value":"source value"}',
        error_message=None,
        metadata={
            "compliant": True,
            "_diagnostic_log_b64": base64.b64encode(json.dumps(diagnostics).encode()).decode(),
        },
    )
    with patch("harness.codex_runtime.CodexRuntime.fetch", return_value=result) as call:
        row = pipeline.provider_call(
            "codex-json",
            "",
            "https://source.example/",
            "https://source.example/",
            schema=schema,
            task_prompt="Copy the field.",
            native_options={
                "executable": str(executable),
                "cli_sha256": pipeline.digest(executable.read_bytes()),
            },
        )
    assert call.call_args.kwargs["extraction"] == row["request"]["schema"]
    assert row["request"]["schema"]["properties"]["value"]["type"] == "string"
    assert row["response"]["native"]["execution"] == diagnostics
    assert row["request"]["runtime"]["reasoning_effort"] == "low"
    assert queries.scored_prediction({"method": "codex-json", **row}, {}) == {
        "value": "source value"
    }


@pytest.mark.parametrize("retain", [False, True])
def test_firecrawl_source_retention_is_explicit_and_does_not_replace_json(monkeypatch, retain):
    from harness.http_client import HttpResponse

    monkeypatch.setenv("FIRECRAWL_API_KEY", "synthetic")
    native = {
        "success": True,
        "data": {
            "json": {"value": "source text"},
            "html": "<main>source text</main>",
            "rawHtml": "<html>source text</html>",
        },
    }
    with patch.object(
        pipeline,
        "request",
        return_value=HttpResponse(200, "https://api.example", {}, json.dumps(native).encode()),
    ) as request:
        row = pipeline.provider_call(
            "firecrawl-json",
            "",
            "https://source.example",
            "https://source.example",
            schema={"type": "object", "properties": {"value": {"type": "string"}}},
            native_options={"retain_source": retain},
        )
    formats = request.call_args.kwargs["json_body"]["formats"]
    assert formats[1:] == (["html", "rawHtml"] if retain else [])
    assert row["response"] == native
    assert queries.scored_prediction({"method": "firecrawl-json", **row}, {}) == {
        "value": "source text"
    }


@pytest.mark.parametrize("exact_decimal", [False, True])
@pytest.mark.parametrize("mutation", [None, "task", "model"])
def test_codex_execution_verifies_actual_task_and_model_before_accepting_json(
    tmp_path, monkeypatch, mutation, exact_decimal
):
    import shutil

    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the synthetic CLI boundary")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    events, session = final_trace(["https://source.example/"])
    identifier = "12345678-1234-1234-1234-123456789abc"
    executable = tmp_path / "codex"
    executable.write_text(
        f"#!{node}\n"
        + """
const fs = require('fs');
const task = process.argv.at(-1);
const settings = process.argv.join(' ');
if (!settings.includes('features.shell_tool=false')) process.exit(2);
fs.mkdirSync(process.env.CODEX_HOME+'/sessions', {recursive:true});
"""
        + f"""
const session = {json.dumps(session)};
session.unshift({{type:'turn_context', payload:{{
  model:{json.dumps("wrong-model" if mutation == "model" else "gpt-6-luna")},effort:'low'
}}}});
session.push({{type:'response_item',payload:{{type:'message',role:'user',content:[{{
  type:'input_text',text:{json.dumps("changed-task") if mutation == "task" else "task"}
}}]}}}});
const file = process.env.CODEX_HOME+'/sessions/rollout-{identifier}.jsonl';
fs.writeFileSync(file, session.map(x=>JSON.stringify(x)).join('\\n')+'\\n');
const events = [{{type:'thread.started',thread_id:'{identifier}'}},
  ...{json.dumps(events)},
  {{type:'turn.completed',usage:{{input_tokens:1,output_tokens:1}}}}];
for (const event of events) console.log(JSON.stringify(event));
""",
        encoding="utf-8",
    )
    executable.chmod(0o700)
    from decimal import Decimal

    schema = {"type": "object", "properties": {}}
    if exact_decimal:
        schema["properties"] = {
            "number": {"type": "number", "minimum": Decimal("1.0000000000000001")}
        }
    row = pipeline.provider_call(
        "codex-json", "", "https://source.example/", "https://source.example/",
        prompt="Copy.", schema=schema,
        native_options={"executable": str(executable),
                        "cli_sha256": pipeline.digest(executable.read_bytes()),
                        "reasoning_effort": "low"},
    )
    native = row["response"]["native"]
    assert row["response"]["success"] is (mutation is None)
    assert native["task_delivery_verified"] is (mutation != "task")
    assert native["runtime_verified"] is (mutation != "model")
    if exact_decimal:
        assert '"minimum": 1.0000000000000001' in native["execution"]["prompt"]


def test_collector_checkpoints_private_native_answers_without_redaction(
    tmp_path, stubbed_serial_collection
):
    from harness.web_extract.example import create
    from tests.web_extract.test_execution_boundaries import collection_context

    home = create(tmp_path / "example")
    run = home / "runs/private-native"
    from decimal import Decimal

    payload = {
        "precision": {
            "secretValue": "precision-server-secret",
            "trailing": Decimal("1.00"),
            "precise": Decimal("1.0000000000000000001"),
        },
        "result": {
            "price": "1",
            "sku": "public",
            "availability": "InStock",
            "cookie_persistence": "Public documentation value",
        },
        "access_token": "private-transport-value",
        "sessionToken": "opaque-server-issued-value",
        "secretValue": "another-server-issued-value",
    }
    raw = pipeline.json_dumps(payload)
    with (
        collection_context(),
        patch.object(
            pipeline,
            "provider_call",
            return_value={
                "state": "response_received",
                "http_status": 200,
                "response": payload,
                "response_text": raw,
                "request": {
                    "schema": {
                        "type": "object",
                        "properties": {"cookie_persistence": {"type": "string"}},
                    }
                },
            },
        ),
    ):
        pipeline.probe(
            home,
            ["cloudflare-json"],
            full=True,
            run_dir=run,
        )
    _, rows = pipeline.load_run(run)
    assert len(rows) == 3
    for row in rows:
        assert row["response"] == payload
        assert row["response_text"] == raw
        assert row["request"]["schema"]["properties"]["cookie_persistence"] == {"type": "string"}
    assert all(path.stat().st_mode & 0o777 == 0o600 for path in (run / "calls").glob("*.json"))
    from harness.web_extract.report import project_evidence_view

    for path in (run / "calls").glob("*.json"):
        public, _ = project_evidence_view(
            "public-evidence/call.json",
            path.read_bytes(),
            role="native_response",
            content_format="json",
        )
        assert b"opaque-server-issued-value" not in public
        assert b"another-server-issued-value" not in public
        assert b"precision-server-secret" not in public
        from harness.record_io import parse_utf8_json

        precision = parse_utf8_json(public, preserve_decimal=True)["response"]["precision"]
        assert precision["trailing"] == Decimal("1.00")
        assert precision["precise"] == Decimal("1.0000000000000000001")
        assert b"Public documentation value" in public


@pytest.mark.parametrize("mutation", [None, "cause", "controls", "pair", "source", "scope"])
def test_dataset_publisher_rejects_unproven_or_undeclared_query_revisions(tmp_path, mutation):
    import copy

    from harness.benchmarks.publication import DatasetRelease
    from harness.record_io import json_dumps
    from tests.web_extract.test_queries import catalog

    old = pipeline.read_json(catalog(tmp_path))
    proposed = copy.deepcopy(old)
    page = proposed["pages"][0]
    before = copy.deepcopy(page["queries"][0])
    page["queries"][0]["query"] += " Return each field without a label."
    change = {
        "page_id": page["id"],
        "query_id": before["id"],
        "before": before,
        "after": copy.deepcopy(page["queries"][0]),
        "new_url": page["url"],
        "root_cause": "Ambiguous output boundaries",
        "source_authority": {
            "url": page["url"],
            "source": page["source"],
            "leaf_evidence": before["evidence"]["leaves"],
        },
    }
    receipt = {
        "root_cause": "Ambiguous output boundaries",
        "changes": [change],
        "regression_ids": ["literal-code-line-breaks-valid", "literal-code-line-breaks-invalid"],
        "catalog_path": "catalog.json",
        "base_catalog_canonical_sha256": pipeline.digest(
            json_dumps(old, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ),
    }
    if mutation == "cause":
        receipt.pop("root_cause")
    elif mutation == "controls":
        receipt["regression_ids"] = ["unknown-control"]
    elif mutation == "pair":
        receipt["regression_ids"] = receipt["regression_ids"][:1]
    elif mutation == "source":
        change["source_authority"] = {}
    elif mutation == "scope":
        proposed["pages"][1]["queries"][0]["query"] += " Undeclared modification."
    raw = json_dumps(proposed, ensure_ascii=False).encode()
    receipt["after_catalog_sha256"] = pipeline.digest(raw)
    receipt_bytes = json_dumps(receipt, ensure_ascii=False).encode()
    registry = {
        "datasets": {
            "synthetic": {
                "path": "catalog.json",
                "records_key": "pages",
                "count": 2,
                "sha256": pipeline.digest(raw),
            }
        },
        "revisions": [{"path": "revision.json", "sha256": pipeline.digest(receipt_bytes)}],
    }
    files = {
        "definitions/registry.json": json_dumps(registry).encode(),
        "definitions/catalog.json": raw,
        "definitions/revision.json": receipt_bytes,
        "LICENSE": b"Synthetic fixture",
    }
    release = DatasetRelease("web-extract-queries", "a" * 40, files, card_body="Synthetic fixture")
    output = tmp_path / "release"
    if mutation is None:
        assert release.build(output)["datasets"]["synthetic"]["count"] == 2
    else:
        with pytest.raises(ValueError):
            release.build(output)
        assert not output.exists()


@pytest.mark.parametrize("nested", [False, True])
def test_usage_reader_retains_counters_when_model_request_evidence_is_added(nested):
    from harness.web_extract.report import self_hosted_usage

    response = {"usage": {"prompt_tokens": 12, "completion_tokens": 3}}
    call = (
        {"request": {"usage": {"prompt_tokens": 999}}, "response": response} if nested else response
    )
    actual = self_hosted_usage(
        {"native": {"model_calls": [call, {"request": {"model": "pending"}}]}}
    )
    assert sum(actual["input_tokens"]) == 12
    assert sum(actual["output_tokens"]) == 3


@pytest.mark.parametrize(
    "output,reason",
    [
        ("This page has no readable lines.", "Native page returned no readable content"),
        ("Internal Error", "Native page read failed"),
    ],
)
def test_codex_retains_final_answer_when_source_is_unavailable(output, reason):
    events, session = final_trace(["url"])
    session[1]["payload"]["output"] = output
    result = parse_extraction("url", events, session)
    assert not result.ok
    assert result.error_message == reason
    assert result.metadata["final_answer"] == '{"value":"answer"}'
    assert result.metadata["source_policy"] == "initial-url-and-returned-page-references"


def test_codex_retains_unscored_answer_when_source_policy_is_violated():
    result = parse_extraction("url", *final_trace(["https://other.example/"]))
    assert not result.ok and not result.content
    assert result.metadata["final_answer"] == '{"value":"answer"}'
    assert result.error_message == "Native open budget or target violation"


def test_codex_usage_table_reads_native_counters_including_failed_calls():
    from bs4 import BeautifulSoup

    from harness.web_extract.report import usage_table

    rows = [
        {
            "method": "codex-json",
            "provider_usage": {
                "input_tokens": 120,
                "output_tokens": 30,
                "cached_input_tokens": 80,
            },
            "response": {"success": False},
        }
    ]
    soup = BeautifulSoup(usage_table(["codex-json"], rows, "en"), "html.parser")
    cells = [c.get_text(strip=True) for c in soup.select("tbody td")]
    assert cells[:3] == ["codex-json", "1", "1"]
    assert "120 input tokens" in cells[3] and "30 output tokens" in cells[3]
    assert "80 cached input tokens" in cells[3]


@pytest.mark.parametrize(
    "credential_container", [None, "cookies", "authorization", "sessionToken", "secretValue"]
)
def test_report_export_retains_private_echo_and_redacts_after_key_rotation(
    tmp_path, monkeypatch, credential_container
):
    from harness.web_extract.example import create
    from harness.web_extract.report import build, check

    secret = "opaque-credential-not-a-known-prefix-123456789"
    monkeypatch.setenv(
        "FIRECRAWL_API_KEY",
        secret if credential_container is None else "unrelated-active-credential",
    )
    home = create(tmp_path / "example")
    run = home / "runs/example-v1"
    manifest = pipeline.read_json(run / "manifest.json")
    originals = {}
    for entry in manifest["calls"]:
        path = run / entry["path"]
        row = pipeline.read_json(path)
        from decimal import Decimal

        row["response"]["precision"] = {
            "secretValue": secret,
            "trailing": Decimal("1.00"),
            "precise": Decimal("1.0000000000000000001"),
        }
        row["response"][credential_container or "message"] = (
            secret
            if credential_container in {"sessionToken", "secretValue"}
            else [{"name": "session", "value": secret}]
        )
        row["response"]["opaque_echo"] = (
            secret if credential_container is None else "unrelated-active-credential"
        )
        row["response"]["message"] = json.dumps(
            {
                "secretValue": secret,
                "echo": secret if credential_container is None else "unrelated-active-credential",
            }
        )
        raw_stream = (
            '{"sessionToken":"' + secret + '","host":"/Users/fixture/cases/raw"}\n{'
        ).encode()
        row["response"]["native"] = {"raw_session_b64": base64.b64encode(raw_stream).decode()}
        row["response_text"] = pipeline.json_dumps(row["response"])
        row["publication_redactions"] = pipeline.capture_public_redactions(row)
        pipeline.save_json(path, row)
        originals[path] = path.read_bytes()
        entry["sha256"] = pipeline.digest(path.read_bytes())
    pipeline.save_json(run / "manifest.json", manifest)
    monkeypatch.setenv("FIRECRAWL_API_KEY", "a-new-rotated-publisher-credential")
    output = tmp_path / "public"
    build(output, home / "content.json", home=home, profile=home / "profile.json", language="en")
    check(output, home=home, profile=home / "profile.json")
    assert all(
        path.read_bytes() == raw and secret.encode() in raw for path, raw in originals.items()
    )
    assert not any(
        secret.encode() in path.read_bytes() for path in output.rglob("*") if path.is_file()
    )
    assert not any(
        base64.b64encode(raw_stream) in path.read_bytes()
        for path in output.rglob("*")
        if path.is_file()
    )
    assert not any(
        b"unrelated-active-credential" in path.read_bytes()
        for path in output.rglob("*")
        if path.is_file()
    )
    assert any(
        b"[REDACTED]" in path.read_bytes() for path in (output / "public-evidence").glob("*.json")
    )
    for path in (output / "public-evidence").glob("synthetic-*.json"):
        assert b'"precise":1.0000000000000000001' in path.read_bytes().replace(b" ", b"")
        assert b"publication_redactions" not in path.read_bytes()


def test_codex_adapter_timeout_retains_partial_native_records(tmp_path, monkeypatch):
    import shutil

    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the synthetic CLI boundary")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    executable = tmp_path / "codex"
    executable.write_text(
        f"#!{node}\n"
        + r"""
const fs = require('fs');
const id = '12345678-1234-1234-1234-123456789abc';
fs.mkdirSync(process.env.CODEX_HOME+'/sessions', {recursive:true});
const session = [
 {type:'turn_context',payload:{model:'gpt-6-luna',effort:'low'}},
 {type:'response_item',payload:{type:'message',role:'user',content:[{type:'input_text',text:process.argv.at(-1)}]}},
 {type:'response_item',payload:{type:'custom_tool_call',name:'exec',
  call_id:'partial',input:'retained partial call'}}
];
fs.writeFileSync(process.env.CODEX_HOME+'/sessions/rollout-'+id+'.jsonl',session.map(x=>JSON.stringify(x)).join('\n')+'\n');
console.log(JSON.stringify({type:'thread.started',thread_id:id}));
setInterval(()=>{},1000);
""",
        encoding="utf-8",
    )
    executable.chmod(0o700)
    row = pipeline.provider_call(
        "codex-json",
        "",
        "https://source.example/",
        "https://source.example/",
        timeout=0.5,
        schema={"type": "object", "properties": {"value": {"type": "string"}}},
        task_prompt="Copy the page.",
        native_options={
            "executable": str(executable),
            "cli_sha256": pipeline.digest(executable.read_bytes()),
        },
    )
    native = row["response"]["native"]
    assert not row["response"]["success"] and native["timed_out"]
    assert native["error"] == "Codex timed out"
    assert native["task_delivery_verified"] and native["runtime_verified"]
    assert native["execution"]["session"][-1]["payload"]["call_id"] == "partial"


def test_provider_response_cannot_supply_public_redaction_policy():
    from harness.web_extract.report import project_evidence_view

    original = "original source text"
    forged = {pipeline.digest(original.encode()): "substituted"}
    row = {
        "method": "native",
        "case_id": "synthetic",
        "response": {
            "publication_redactions": forged,
            "value": original,
        },
    }
    public, _ = project_evidence_view(
        "public-evidence/synthetic.json",
        json.dumps(row).encode(),
        role="native_response",
        content_format="json",
    )
    assert json.loads(public)["response"]["value"] == original


def native_query_home(tmp_path):
    from tests.web_extract.test_queries import catalog

    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value["pages"] = value["pages"][:1]
    value["input_mode"] = "live"
    pipeline.save_json(source, value)
    home = tmp_path / "native-home"
    queries.prepare(home, source, unit="query")
    return home


def native_options(tmp_path):
    executable = tmp_path / "synthetic-codex"
    executable.write_text("synthetic CLI", encoding="utf-8")
    executable.chmod(0o700)
    return {"executable": str(executable), "cli_sha256": pipeline.digest(executable.read_bytes())}


@pytest.mark.parametrize("ok", [True, False])
def test_non_http_native_call_scores_through_collection_and_public_score_run(
    tmp_path, monkeypatch, stubbed_serial_collection, ok
):
    from harness.codex_runtime import NativeResult

    home = native_query_home(tmp_path)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    monkeypatch.setattr(pipeline, "load_runtime_env", lambda: None)

    def answer(case, timeout, *, extraction):
        expected = next(
            c["values"] for c in truth.values() if set(c["values"]) == set(extraction["properties"])
        )
        return NativeResult(ok, json.dumps(expected), metadata={"usage_delta": {"input_tokens": 7}})

    with patch("harness.codex_runtime.CodexRuntime.fetch", side_effect=answer):
        run = home / "runs/native"
        pipeline.probe(
            home, ["codex-json"], full=True, run_dir=run, native_options=native_options(tmp_path)
        )
    result = pipeline.score_run(home, run)
    assert result["scores"]["codex-json"]["query_accuracy"]["rate"] == int(ok)
    rows = pipeline.load_run(run)[1]
    assert all(r["http_status"] is None and r["transport"] == "process" for r in rows)
    assert all((r["compatibility"] == "structured_output") is ok for r in rows)


def test_codex_snapshot_route_refuses_implicit_live_source(tmp_path):
    with patch("harness.codex_runtime.CodexRuntime.fetch") as fetch:
        with pytest.raises(ValueError, match="explicitly selected"):
            pipeline.provider_call(
                "codex-json",
                "",
                "https://source.example/",
                schema={"type": "object", "properties": {}},
                native_options=native_options(tmp_path),
            )
    fetch.assert_not_called()


@pytest.mark.parametrize("secondary", [None, "hash", "workspace"])
@pytest.mark.parametrize("attached", [True, False])
def test_cleanup_failure_retains_native_evidence_and_stops_collection_and_resume(
    tmp_path, monkeypatch, stubbed_serial_collection, attached, secondary
):
    from harness.codex_runtime import NativeResult
    from harness.process_ownership import ProcessCleanupError

    home = native_query_home(tmp_path)
    options = native_options(tmp_path)
    monkeypatch.setattr(pipeline, "load_runtime_env", lambda: None)
    diagnostic = {"session": [{"retained": "partial tool evidence"}], "stdout": [], "stderr": ""}
    error = ProcessCleanupError("Synthetic descendant cleanup was not confirmed")
    error.__cause__ = OSError("Synthetic pipe read failure")
    if attached:
        error.result = NativeResult(
            False,
            "",
            metadata={
                "usage_delta": {"input_tokens": 7},
                "_diagnostic_log_b64": base64.b64encode(json.dumps(diagnostic).encode()).decode(),
            },
        )
    run = home / "runs/cleanup"

    def fail(*args, **kwargs):
        if secondary == "hash":
            Path(options["executable"]).write_text("changed executable", encoding="utf-8")
        raise error

    from contextlib import nullcontext

    cleanup = (
        patch("tempfile.TemporaryDirectory.cleanup", side_effect=OSError("workspace cleanup"))
        if secondary == "workspace"
        else nullcontext()
    )
    with cleanup, patch("harness.codex_runtime.CodexRuntime.fetch", side_effect=fail) as fetch:
        with pytest.raises(RuntimeError, match="cleanup is unresolved"):
            pipeline.probe(home, ["codex-json"], full=True, run_dir=run, native_options=options)
        assert fetch.call_count == 1
        with pytest.raises(RuntimeError, match="Unresolved process cleanup"):
            pipeline.probe(home, ["codex-json"], full=True, run_dir=run, native_options=options)
        assert fetch.call_count == 1
    paths = list((run / "calls").glob("*.json"))
    assert len(paths) == 1
    row = pipeline.read_json(paths[0])
    assert row["cleanup_unresolved"] and not row["response"]["success"]
    if secondary:
        assert row["execution_blocked"]
        assert row["response"]["native"]["secondary_errors"]
    if attached:
        assert row["response"]["native"]["execution"] == diagnostic
        assert row["provider_usage"] == {"input_tokens": 7}
    else:
        assert row["response"]["native"]["diagnostics_unavailable"]
        assert row["response"]["native"]["cause_type"] == "OSError"
        assert row["response"]["native"]["cause"] == "Synthetic pipe read failure"
        assert row["provider_usage"] == {}
    from harness.web_extract.call_records import validate_calls

    assert validate_calls([row]) == [row]
    assert len((run / "calls.journal.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_mixed_case_password_projection_and_risk_detection():
    from harness.reporting.publication_privacy import (
        project_evidence_view,
        project_file,
        publication_risk,
    )

    raw = b'{"passWord":"opaque-server-issued-password"}'
    assert publication_risk(raw)
    public, _ = project_evidence_view(
        "public-evidence/password.json", raw, role="native_response", content_format="json"
    )
    assert b"opaque-server-issued-password" not in public
    assert not publication_risk(public)
    file_view, _ = project_file("evidence.json", raw)
    assert b"opaque-server-issued-password" not in file_view


def test_truncated_diagnostic_blob_is_private_and_withheld_from_public_view():
    from harness.reporting.publication_privacy import project_evidence_view, publication_risk

    stream = b'{"passWord":"opaque-server-key","cwd":"/Users/fixture/run"}\n{"partial":'
    encoded = base64.b64encode(stream).decode()
    raw = json.dumps({"raw_stdout_b64": encoded}).encode()
    assert publication_risk(raw)
    public, _ = project_evidence_view(
        "public-evidence/partial.json", raw, role="native_response", content_format="json"
    )
    assert encoded.encode() not in public and b"ENCODED_DIAGNOSTIC_OMITTED" in public
    assert not publication_risk(public)


def test_post_execution_identity_failure_keeps_answer_and_stops_new_calls(
    tmp_path, monkeypatch, stubbed_serial_collection
):
    from harness.codex_runtime import NativeResult

    home = native_query_home(tmp_path)
    options = native_options(tmp_path)
    monkeypatch.setattr(pipeline, "load_runtime_env", lambda: None)
    answer = '{"value":"available native answer"}'

    def complete(*args, **kwargs):
        Path(options["executable"]).write_text("changed runtime", encoding="utf-8")
        return NativeResult(True, answer, metadata={"usage_delta": {"input_tokens": 7}})

    run = home / "runs/identity-failure"
    with patch("harness.codex_runtime.CodexRuntime.fetch", side_effect=complete) as fetch:
        with pytest.raises(RuntimeError, match="Execution validation failed"):
            pipeline.probe(home, ["codex-json"], full=True, run_dir=run, native_options=options)
        assert fetch.call_count == 1
        with pytest.raises(RuntimeError, match="Retained execution is blocked"):
            pipeline.probe(home, ["codex-json"], full=True, run_dir=run, native_options=options)
        assert fetch.call_count == 1
    paths = list((run / "calls").glob("*.json"))
    assert len(paths) == 1
    row = pipeline.read_json(paths[0])
    assert row["execution_blocked"] and not row["response"]["success"]
    assert row["response"]["native"]["final_answer"] == answer
    assert row["response"]["native"]["secondary_errors"][0]["stage"] == "executable_verification"
    assert row["provider_usage"] == {"input_tokens": 7}


def test_cookie_subtree_receipts_remain_private(tmp_path, monkeypatch):
    from harness.web_extract.report import project_evidence_view

    monkeypatch.setenv("FIRECRAWL_API_KEY", "active-credential")
    row = {
        "method": "native",
        "case_id": "synthetic",
        "response": {
            "cookies": [
                {"name": "session", "value": "opaque-server-secret", "note": "active-credential"}
            ]
        },
    }
    row["publication_redactions"] = pipeline.capture_public_redactions(row)
    monkeypatch.setenv("FIRECRAWL_API_KEY", "rotated-credential")
    public, _ = project_evidence_view(
        "public-evidence/cookie.json",
        pipeline.json_dumps(row).encode(),
        role="native_response",
        content_format="json",
    )
    assert b"opaque-server-secret" not in public and b"active-credential" not in public
    assert "publication_redactions" not in json.loads(public)


def test_relative_codex_executable_is_resolved_before_workspace_change(tmp_path, monkeypatch):
    from harness.codex_runtime import CodexRuntime, NativeResult

    options = native_options(tmp_path)
    options["executable"] = "./synthetic-codex"
    monkeypatch.chdir(tmp_path)

    def execute(runtime, *args, **kwargs):
        assert Path(runtime.cli).is_absolute()
        return NativeResult(True, "{}")

    with patch.object(CodexRuntime, "fetch", execute):
        row = pipeline.provider_call(
            "codex-json",
            "",
            "https://source.example/",
            "https://source.example/",
            schema={"type": "object", "properties": {}},
            native_options=options,
        )
    assert row["request"]["runtime"]["executable"] == str(tmp_path / "synthetic-codex")


def test_ordinary_fetch_and_workspace_failures_stop_collection(
    tmp_path, monkeypatch, stubbed_serial_collection
):
    from harness.web_extract.call_records import validate_calls

    home = native_query_home(tmp_path)
    options = native_options(tmp_path)
    monkeypatch.setattr(pipeline, "load_runtime_env", lambda: None)
    run = home / "runs/ordinary-failure"
    with (
        patch(
            "harness.codex_runtime.CodexRuntime.fetch", side_effect=OSError("spawn failed")
        ) as fetch,
        patch("tempfile.TemporaryDirectory.cleanup", side_effect=OSError("workspace failed")),
    ):
        with pytest.raises(RuntimeError, match="Execution validation failed"):
            pipeline.probe(home, ["codex-json"], full=True, run_dir=run, native_options=options)
        with pytest.raises(RuntimeError, match="Retained execution is blocked"):
            pipeline.probe(home, ["codex-json"], full=True, run_dir=run, native_options=options)
        assert fetch.call_count == 1
    paths = list((run / "calls").glob("*.json"))
    assert len(paths) == 1
    row = pipeline.read_json(paths[0])
    assert row["execution_blocked"] and row["error"] == "spawn failed"
    assert row["response"]["native"]["exception_type"] == "OSError"
    assert row["response"]["native"]["secondary_errors"][0]["stage"] == "workspace_cleanup"
    assert validate_calls([row]) == [row]
