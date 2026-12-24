"""EveryInfra hosted read adapter contracts, projection, and runner smoke tests."""
from __future__ import annotations

import json
from dataclasses import asdict
from unittest.mock import patch

import pytest

from harness.http_client import HttpResponse
from harness.web_fetch.artifacts import verify_record_artifacts
from harness.web_fetch.native_projection import require_native_answer_projection
from harness.web_fetch.native_routes import NativeRouteLedger
from harness.web_fetch.providers import build_provider
from harness.web_fetch.report_build import build_report
from harness.web_fetch.runner import run_evaluation
from lexbench_webfetch.models import EvalCase


def _case(url="https://example.com/article", track="web", task_kind="body"):
    return EvalCase(
        "everyinfra-smoke",
        "EveryInfra smoke",
        url,
        "static",
        [],
        track=track,
        task_kind=task_kind,
        source_benchmark={"input_media_kind": "html_page"},
    )


def _valid_payload(content="# Native Markdown body", title="Native title", url="https://example.com/article"):
    return {
        "id": "req-everyinfra-read-1",
        "tool": "read",
        "results": [{"title": title, "url": url, "content": content}],
        "billing": {"charged": True, "charged_usd": 0.000694},
    }


def test_everyinfra_read_validates_and_builds_canonical_request():
    missing = build_provider("everyinfra-read", {"type": "everyinfra_read"})
    assert "api_key" in missing.validate()

    provider = build_provider(
        "everyinfra-read",
        {"type": "everyinfra_read", "api_key": "test-key", "uniform_native_parameters": True},
    )
    assert provider.validate() == []

    case = _case("https://example.com/path with spaces")
    endpoint, arguments = provider.native_http_arguments(case, 30)
    assert endpoint == "https://api.everyinfra.com/api/v1/search"
    assert arguments["method"] == "POST"
    assert arguments["headers"] == {"Authorization": "Bearer test-key"}
    assert arguments["json_body"] == {
        "tool": "read",
        "params": {"url": "https://example.com/path%20with%20spaces"},
    }
    body = json.loads(json.dumps(arguments["json_body"]))
    assert provider.normalize_native_http_body(body, case) is True
    assert body == {"tool": "read", "params": {"url": "<input-url>"}}
    assert provider.normalize_native_http_body({"tool": "web", "params": {"url": case.url}}, case) is False


def test_everyinfra_read_projects_native_fields_and_frozen_ledger():
    provider = build_provider(
        "everyinfra-read",
        {"type": "everyinfra_read", "api_key": "test-key", "uniform_native_parameters": True},
    )
    case = _case()
    ledger = NativeRouteLedger([case], [provider], timeout_seconds=30)
    raw = json.dumps(_valid_payload()).encode()
    with patch("harness.web_fetch.providers.hosted_fetch.request", return_value=HttpResponse(200, "", {}, raw)):
        result = provider.fetch(case, 30, native_route_ledger=ledger)

    assert result.ok is True
    assert result.content == "# Native Markdown body"
    assert result.title == "Native title"
    assert result.final_url == "https://example.com/article"
    assert result.metadata["request_id"] == "req-everyinfra-read-1"
    assert result.metadata["upstream_http_status_available"] is False
    assert result.metadata["upstream_status"] is None
    assert result.metadata["client_retries"] == 0
    require_native_answer_projection(
        result.content,
        result.metadata,
        raw,
        title=result.title,
        final_url=result.final_url,
        request_url=case.url,
    )


def test_everyinfra_read_handles_empty_results_and_wrong_fields():
    provider = build_provider("everyinfra-read", {"type": "everyinfra_read", "api_key": "test-key"})
    case = _case()

    empty_raw = json.dumps({"id": "req-empty", "tool": "read", "results": []}).encode()
    with patch("harness.web_fetch.providers.hosted_fetch.request", return_value=HttpResponse(200, "", {}, empty_raw)):
        empty_result = provider.fetch(case, 30)
    assert empty_result.ok is False
    assert empty_result.error_type == "empty_content"
    assert empty_result.content == ""
    require_native_answer_projection(
        empty_result.content,
        empty_result.metadata,
        empty_raw,
        title=empty_result.title,
        final_url=empty_result.final_url,
        request_url=case.url,
    )

    wrong_raw = json.dumps({"content": "Wrong field"}).encode()
    with patch("harness.web_fetch.providers.hosted_fetch.request", return_value=HttpResponse(200, "", {}, wrong_raw)):
        wrong_result = provider.fetch(case, 30)
    assert wrong_result.ok is False
    assert wrong_result.error_type == "invalid_response"
    assert wrong_result.content == ""
    require_native_answer_projection(
        wrong_result.content,
        wrong_result.metadata,
        wrong_raw,
        title=wrong_result.title,
        final_url=wrong_result.final_url,
        request_url=case.url,
    )


@pytest.mark.parametrize(
    "status,expected_error",
    [(401, "authentication"), (402, "quota"), (403, "authentication"), (429, "rate_limit"), (503, "api_error")],
)
def test_everyinfra_read_classifies_http_errors_without_retries(status, expected_error):
    provider = build_provider("everyinfra-read", {"type": "everyinfra_read", "api_key": "test-key"})
    raw = json.dumps({"error": {"code": "err", "message": "failed"}}).encode()
    with patch("harness.web_fetch.providers.hosted_fetch.request", return_value=HttpResponse(status, "", {}, raw)) as mock_req:
        result = provider.fetch(_case(), 30)
    assert mock_req.call_count == 1
    assert result.ok is False
    assert result.content == ""
    assert result.error_type == expected_error
    assert result.metadata["api_http_status"] == status
    assert result.metadata["service_error"] == {"code": "err", "message": "failed"}


def test_everyinfra_read_runner_and_local_html_report(tmp_path):
    provider = build_provider(
        "everyinfra-read",
        {"type": "everyinfra_read", "api_key": "test-key", "uniform_native_parameters": True},
    )
    case = _case()
    dataset = {"tool": "web_fetch", "id": "everyinfra-fixture", "cases": [asdict(case)]}
    source = tmp_path / "dataset.json"
    source.write_text(json.dumps(dataset), encoding="utf-8")
    raw = json.dumps(_valid_payload()).encode()

    with patch("harness.web_fetch.providers.hosted_fetch.request", return_value=HttpResponse(200, "", {}, raw)):
        records, summary = run_evaluation(
            output_dir=tmp_path / "run",
            dataset_meta=dataset,
            dataset_path=source,
            cases=[case],
            providers=[provider],
            provider_config_path=tmp_path / "providers.json",
            runs=1,
            timeout=30,
            delay=0,
            reference_policy="frozen_existing",
        )

    assert len(records) == 1
    assert records[0]["ok"] is True
    assert summary["providers"]["everyinfra-read"]["attempts"] == 1
    assert summary["providers"]["everyinfra-read"]["transport_success_rate"] == 1.0
    verify_record_artifacts(tmp_path / "run", records[0], native_cases={case.id: asdict(case)})
    report_path = build_report(tmp_path / "run", tmp_path / "run" / "report", diagnostic_preview=True, language="en")
    assert report_path.is_file()
    assert (tmp_path / "run" / "report" / "index.html").is_file()
