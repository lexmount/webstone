"""Case drill-down preserves frozen verdicts and exposes the bound answer evidence."""

from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from harness.web_extract import query_contract, query_details, report
from harness.web_extract.pipeline import digest, read_json, save_json
from tests.web_extract.test_saved_query_evidence import saved_native


@pytest.fixture
def detail_report(tmp_path):
    source, _, home, truth = saved_native(tmp_path)
    cid = next(iter(truth))
    request_path = source / "cases/0001/request.json"
    request = read_json(request_path)
    actual = read_json(source / "cases/0001/answer.json")
    case = {
        **request,
        "page_id": truth[cid]["task"]["page_id"],
        "query_id": truth[cid]["task"]["queries"][0]["id"],
        "reference": truth[cid]["values"],
        "domain": "example.com",
    }
    actual_score = query_contract.score(truth, {cid: actual})
    empty_score = query_contract.score(truth, {cid: None})
    root = tmp_path / "inputs"
    root.mkdir()

    def binding(path):
        return {"path": str(path), "sha256": digest(path.read_bytes())}

    scores_path = root / "scores.json"
    save_json(scores_path, actual_score)
    empty_scores_path = root / "missing-scores.json"
    save_json(empty_scores_path, empty_score)
    call_path = root / "call.json"
    row = {
        "case_id": cid,
        "method": "api",
        "input_sha256": digest(request_path.read_bytes()),
        "response_text": "saved native response",
        "normalized_fields": actual,
        "request": {
            "source_url": request["url"],
            "schema": request["schema"],
            "native_options": {"javascript": True},
        },
        "http_status": 200,
        "elapsed_seconds": 1.5,
        "state": "response_received",
    }
    save_json(call_path, row)
    native_parts = {
        name: binding(source / "cases/0001" / (name + ".json"))
        for name in ("request", "metadata", "completion", "answer")
    }
    common = {
        "run_id": "synthetic-run",
        "scores": binding(scores_path),
        "request_hashes": {cid: digest(request_path.read_bytes())},
    }
    index = {
        "schema": "web-extract-query-details/1",
        "scorer": binding(home / "dataset/evaluate.py"),
        "methods": {
            "api": {**common, "method": "api", "kind": "calls", "calls": {cid: binding(call_path)}},
            "native": {
                **common,
                "method": "native",
                "kind": "native-subagent",
                "cases": {cid: native_parts},
            },
            "missing": {
                **common,
                "method": "missing",
                "kind": "unavailable",
                "scores": binding(empty_scores_path),
                "unavailable_reason": "Original response file is absent.",
            },
        },
    }
    index_path = root / "detail-inputs.json"
    save_json(index_path, index)
    content = root / "content.json"
    model = {"query_details": {"path": index_path.name, "sha256": digest(index_path.read_bytes())}}
    save_json(content, model)
    methods = {}
    for method in index["methods"]:
        score = empty_score if method == "missing" else actual_score
        methods[method] = {
            "results": {
                cid: {
                    "accepted": score["requests"][0]["accepted"],
                    "schema_valid": score["requests"][0]["schema_valid"],
                    "elapsed_seconds": read_json(source / "cases/0001/metadata.json")[
                        "extraction_seconds"
                    ]
                    if method == "native"
                    else 1.5,
                    "http_status": None if method == "native" else 200,
                    "structured": method != "missing",
                    "failure_stage": "provider_response" if method == "missing" else "",
                }
            }
        }
    matrix = {"cases": {cid: case}, "methods": methods}
    labels = {"api": "API", "native": "Native", "missing": "Missing"}
    output = tmp_path / "report"
    records, receipts = query_details.assemble(matrix, model, content, home, output=output)
    (output / "zh").mkdir()
    path = output / "zh" / (query_details.case_route(cid) + ".html")
    page = report.page(
        "zh",
        "results",
        "Synthetic case",
        query_details.case_body(cid, case, records[cid], labels),
        detail=True,
        state="query-diagnostic",
    )
    path.write_text(page, encoding="utf-8")
    return output, path, matrix, labels, records, receipts, model, content, home, call_path


def test_real_api_native_and_missing_detail_sources_preserve_scores(detail_report):
    output, _, matrix, labels, records, receipts, *_ = detail_report
    query_details.check_pages(output, matrix, labels)
    value = next(iter(records.values()))
    assert value["methods"]["api"]["actual"] == value["methods"]["native"]["actual"]
    assert value["methods"]["api"]["replay_matches_saved"]
    assert value["methods"]["missing"]["actual_available"] is False
    assert "diagnostic_replay" not in value["methods"]["missing"]
    assert all(receipt["provider_calls_added"] == 0 for receipt in receipts)


@pytest.mark.parametrize("damage", ["actual", "verdict", "target", "method", "error"])
def test_detail_gate_rejects_wrong_evidence_and_broken_targets(detail_report, damage):
    output, path, matrix, labels, *_ = detail_report
    page = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    if damage == "actual":
        page.select_one("[data-query-actual] pre").string = '{"invented":true}'
    elif damage == "verdict":
        page.select_one("[data-query-detail-summary] tbody tr td:nth-child(2)").string = "Wrong"
    elif damage == "target":
        page.select_one("[data-query-detail-summary] a")["href"] = "#missing-target"
    elif damage == "method":
        page.select_one("[data-query-method]").decompose()
    else:
        page.select_one("[data-result-logs]").decompose()
    path.write_text(str(page), encoding="utf-8")
    with pytest.raises(ValueError, match="Query detail|Failed result"):
        query_details.check_pages(output, matrix, labels)


def test_changed_source_file_is_rejected_before_rendering(detail_report):
    output, _, matrix, _, _, _, model, content, home, call = detail_report
    row = read_json(call)
    row["normalized_fields"] = {"invented": True}
    save_json(call, row)
    with pytest.raises(ValueError, match="evidence changed"):
        query_details.assemble(matrix, model, content, home)


def test_changed_saved_score_cannot_be_patched_in_detail_data(detail_report):
    output, _, matrix, labels, *_ = detail_report
    cid = next(iter(matrix["cases"]))
    path = output / "public-evidence/query-details" / (query_details.case_route(cid) + ".json")
    value = read_json(path)
    value["methods"]["api"]["summary"]["accepted"] = False
    save_json(path, value)
    with pytest.raises(ValueError, match="saved result changed"):
        query_details.check_pages(output, matrix, labels)


def test_field_comparison_uses_frozen_text_and_array_equality():
    query = {
        "answer": {"items": [1, 2], "title": "  A  B "},
        "equality": {"paths": {"/items": {"array": "unordered"}}},
    }
    checks = query_details.field_checks(
        vars(query_contract), query, {"items": [2, 1], "title": "A B", "extra": 1}
    )
    assert [row["state"] for row in checks] == ["equal", "equal", "extra"]


@pytest.mark.parametrize("width,theme", [(390, "dark"), (1280, "light")])
def test_detail_browser_navigation_keyboard_and_usable_layout(detail_report, width, theme):
    playwright = pytest.importorskip("playwright.sync_api")
    from harness.reporting.visual import browser_executable, local_report_server
    from harness.web_extract import query_report

    try:
        binary = browser_executable()
    except ValueError:
        pytest.skip("Install Chromium or set WEBSTONE_TEST_BROWSER_BINARY")
    output, path, matrix, labels, records, *_ = detail_report
    cid = next(iter(matrix["cases"]))
    path.write_text(
        report.page(
            "zh",
            "results",
            "Synthetic case",
            query_details.case_body(cid, matrix["cases"][cid], records[cid], labels),
            detail=True,
            state="query-diagnostic",
            sidebar=query_report.SIDEBAR,
        ),
        encoding="utf-8",
    )
    (output / "style.css").write_text(
        report.CSS + query_report.STYLE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (output / "app.js").write_text(report.JS, encoding="utf-8")
    with local_report_server(output) as origin, playwright.sync_playwright() as engine:
        browser = engine.chromium.launch(executable_path=binary, headless=True)
        try:
            page = browser.new_page(viewport={"width": width, "height": 900}, color_scheme=theme)
            page.goto(origin + "/zh/" + path.name)
            assert page.evaluate("document.documentElement.scrollWidth") <= width + 1
            main_width = page.locator("main").bounding_box()["width"]
            if width < 700:
                assert main_width >= width - 4
                assert page.locator(".page-head").bounding_box()["width"] >= width - 4
                assert page.locator(".query-sidebar").bounding_box()["width"] >= width - 4
            else:
                assert main_width >= 900
            anchor = query_details.method_anchor("native")
            page.locator('[data-query-detail-summary] a[href$="#' + anchor + '"]').click()
            panel = page.locator("#" + anchor)
            playwright.expect(panel).to_have_attribute("open", "")
            control = panel.locator("[data-query-response] summary")
            control.focus()
            page.keyboard.press("Enter")
            playwright.expect(panel.locator("[data-query-response]")).to_have_attribute("open", "")
            page.keyboard.press("Enter")
            playwright.expect(panel.locator("[data-query-response]")).not_to_have_attribute(
                "open", ""
            )
            missing = query_details.method_anchor("missing")
            page.locator('[data-query-detail-summary] a[href$="#' + missing + '"]').click()
            playwright.expect(
                page.locator("#" + missing + " [data-query-evidence-unavailable]")
            ).to_be_visible()
            assert page.locator("#" + missing + " [data-query-actual]").count() == 0
        finally:
            browser.close()


def _refresh_detail_binding(model, content, index, path, item):
    item["sha256"] = digest(path.read_bytes())
    save_json(content.parent / "detail-inputs.json", index)
    model["query_details"]["sha256"] = digest((content.parent / "detail-inputs.json").read_bytes())


def test_native_completion_cannot_be_borrowed_from_another_child(detail_report):
    _, _, matrix, _, _, _, model, content, home, _ = detail_report
    cid = next(iter(matrix["cases"]))
    index = read_json(content.parent / "detail-inputs.json")
    item = index["methods"]["native"]["cases"][cid]["metadata"]
    path = Path(item["path"])
    metadata = read_json(path)
    metadata["subagent_id"] = "a-different-child"
    save_json(path, metadata)
    _refresh_detail_binding(model, content, index, path, item)
    with pytest.raises(ValueError, match="completion identity differs"):
        query_details.assemble(matrix, model, content, home)


def test_public_projection_keeps_private_response_and_saved_score_unchanged(detail_report):
    _, _, matrix, _, _, _, model, content, home, call = detail_report
    cid = next(iter(matrix["cases"]))
    row = read_json(call)
    row["response_text"] = '{"error":"/Users/example/private-run/trace.log"}'
    save_json(call, row)
    index = read_json(content.parent / "detail-inputs.json")
    _refresh_detail_binding(model, content, index, call, index["methods"]["api"]["calls"][cid])
    records, receipts = query_details.assemble(matrix, model, content, home)
    actual = records[cid]["methods"]["api"]
    assert actual["summary"] == matrix["methods"]["api"]["results"][cid]
    assert actual["replay_matches_saved"]
    assert "/Users/example" not in actual["raw_response"]
    assert "/Users/example" in read_json(call)["response_text"]
    assert receipts[0]["redactions"]["local_path"] > 0
