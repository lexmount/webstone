import pytest
from bs4 import BeautifulSoup

from harness.reporting.presentation import check_presentation
from harness.web_extract import query_report


def test_archived_edition_enters_board_without_replacing_current_tasks(tmp_path):
    import json
    import zipfile

    from harness.web_extract.pipeline import digest

    source = {
        "cases": {"new-a": {"page_id": "page"}, "new-b": {"page_id": "page"}},
        "methods": {"engine": {
            "page_all_correct": {"accepted": 0, "total": 1, "rate": 0},
            "results": {
                cid: {"accepted": cid == "new-a", "structured": True, "http_status": 200}
                for cid in ("new-a", "new-b")
            },
        }},
    }
    raw = json.dumps(source).encode()
    manifest = {"mode": "query-diagnostic", "case_count": 2,
                "files": {query_report.DATA: digest(raw)},
                "method_labels": {"engine": "Source engine"},
                "prices": {"engine": {"usd_per_1000": "Unavailable"}}}
    manifest_raw = json.dumps(manifest).encode()
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("report-manifest.json", manifest_raw)
        bundle.writestr(query_report.DATA, raw)
    model = {"participants": {"current": {}},
             "assets": [{"path": "assets/source.zip", "source": str(archive),
                         "sha256": digest(archive.read_bytes())}],
             "leaderboard_reports": [{"archive": "assets/source.zip",
                                      "manifest_sha256": digest(manifest_raw),
                                      "methods": {"engine": {
                                          "participant": "other-edition",
                                          "label": "Engine · other edition",
                                          "source_label": "Source engine"}}}]}
    current = {"cases": {"old": {}}, "methods": {"current": {
        "results": {"old": {"accepted": False, "structured": False, "http_status": None}},
        "page_all_correct": {"accepted": 0, "total": 1}}}}
    binding = model["leaderboard_reports"][0]
    selection = binding["methods"]["engine"]
    selection["replace_current"] = "false"
    with pytest.raises(ValueError, match="replace_current"):
        query_report.archived_leaderboard_reports(model)
    del selection["replace_current"]
    current["leaderboard_reports"] = query_report.archived_leaderboard_reports(model)
    board, labels, _ = query_report.leaderboard_view(current, {"current": "Current"}, {})
    document = BeautifulSoup(query_report.metric_table(board, labels), "html.parser")
    rows = [[c.get_text(strip=True) for c in row.select("td")]
            for row in document.select("tbody tr")]
    assert rows[0][:3] == ["Engine · other edition", "1 / 2", "50.00%"]
    assert rows[1][:3] == ["Current", "0 / 1", "0.00%"]
    assert set(current["methods"]) == {"current"}
    assert board["cases"] == current["cases"]
    check_presentation(document)
    source_view = current["leaderboard_reports"][0]
    current["dataset_edition"] = "v1.0"
    with pytest.raises(ValueError, match="dataset edition"):
        query_report.leaderboard_view(current, {"current": "Current"}, {})
    source_view["dataset_edition"] = "v2.0"
    source_view["replaces"] = {"other-edition": "current"}
    board, labels, prices = query_report.leaderboard_view(
        current, {"current": "Current"}, {"current": {}}
    )
    assert set(board["methods"]) == set(labels) == set(prices) == {"other-edition"}
    assert set(current["methods"]) == {"current"}
    document = BeautifulSoup(query_report.metric_table(board, labels), "html.parser")
    assert document.select_one("sup.dataset-edition").get_text() == "v2.0"
    assert len(document.select("tbody tr")) == 1
    source_view["reviews"] = {"other-edition": {
        "reviewed": 0, "total": 2, "scope": "Machine only", "status": "New", "remaining": "All"
    }}
    model["result_reviews"] = {"current": {
        "status": "Historical", "total": 1, "reviewed": 0, "scope": "Old", "remaining": "All"
    }}
    review = query_report.audit_reviews(model, current, {"current": "Current"})
    assert "Machine only" in review and "Historical" in review
    model["leaderboard_reports"][0]["methods"]["engine"]["participant"] = "current"
    with pytest.raises(ValueError, match="participant or population"):
        query_report.archived_leaderboard_reports(model)
    model["leaderboard_reports"][0]["methods"]["engine"]["participant"] = "other-edition"
    with zipfile.ZipFile(archive, "a") as bundle:
        bundle.writestr("undeclared.txt", "unbound file")
    model["assets"][0]["sha256"] = digest(archive.read_bytes())
    with pytest.raises(ValueError, match="files differ"):
        query_report.archived_leaderboard_reports(model)


def test_query_comparison_ranks_exact_acceptance_and_keeps_transport_count():
    cases = {"one": {"page_id": "page"}, "two": {"page_id": "page"}}

    def method(accepted, statuses):
        return {
            "page_all_correct": {"accepted": 0, "total": 1},
            "results": {
                case: {
                    "accepted": case in accepted,
                    "structured": status == 200,
                    "http_status": status,
                }
                for case, status in zip(cases, statuses, strict=True)
            },
        }

    matrix = {
        "cases": cases,
        "methods": {
            "no-answer": method(set(), [200, None]),
            "accepted": method({"one"}, [200, 200]),
        },
    }
    matrix["methods"]["no-answer"]["results"]["two"]["elapsed_seconds"] = 2.75
    matrix["methods"]["accepted"]["results"]["one"]["elapsed_seconds"] = 1
    matrix["methods"]["accepted"]["results"]["two"]["elapsed_seconds"] = 3
    labels = {"no-answer": "No correct answer", "accepted": "One correct answer"}
    prices = {"accepted": {"usd_per_1000": "$4"}, "no-answer": {"usd_per_1000": "$9"}}
    document = BeautifulSoup(query_report.metric_table(matrix, labels, prices), "html.parser")
    check_presentation(document)
    rows = [
        [cell.get_text(strip=True) for cell in row.select("td")]
        for row in document.select("tbody tr")
    ]
    assert rows == [
        ["One correct answer", "1 / 2", "50.00%", "0 / 1", "2.000", "2.000", "3.000",
         "$4", "—", "2 / 2", "2", "0"],
        ["No correct answer", "0 / 2", "0.00%", "0 / 1", "2.750", "2.750", "2.750",
         "$9", "—", "1 / 2", "1", "1"],
    ]
    assert [cell.get_text(strip=True) for cell in document.select(".comparison-winner")] == [
        "50.00%"
    ]

    assert "计时 / 全部" in document.thead.get_text()
    matrix["methods"]["no-answer"]["results"]["one"]["elapsed_seconds"] = 0
    complete = BeautifulSoup(query_report.metric_table(matrix, labels, prices), "html.parser")
    assert "计时 / 全部" not in complete.thead.get_text()
    for row in complete.tbody.select("tr"):
        assert len(row.select("td")) == len(complete.select("thead th")) == 11
    assert [cell.text for cell in complete.tbody.tr.select("td")[-2:]] == ["2", "0"]


def test_revision_shows_frozen_and_recalculated_acceptance():
    matrix = {
        "cases": {"one": {}, "two": {}},
        "methods": {
            "corrected": {
                "results": {"one": {"accepted": True}, "two": {"accepted": False}},
                "revision": {"previous_accepted": 0, "changed_cases": ["one"]},
            },
            "unrevised": {},
        },
    }
    labels = {"corrected": "Corrected", "unrevised": "Unrevised"}
    document = BeautifulSoup(query_report.revision_table(matrix, labels), "html.parser")
    rows = document.select("[data-query-revision] tbody tr")
    assert [[cell.get_text(strip=True) for cell in row.select("td")] for row in rows] == [
        ["Corrected", "0 / 2 (0.00%)", "1 / 2 (50.00%)", "one"],
    ]


@pytest.fixture
def synthetic_query_report(tmp_path, monkeypatch):
    """Use real rendering/checks with an independently frozen synthetic matrix."""
    from harness.web_extract import report
    from harness.web_extract.example import create
    from harness.web_extract.pipeline import digest, read_json, save_json

    home = create(tmp_path / "initial", mode="field-extraction-cohort")
    content = home / "content.json"
    model = read_json(content)
    cases = {
        "case-1": {"page_id": "page", "query_id": "title"},
        "case-2": {"page_id": "page", "query_id": "authors"},
    }
    for case in cases.values():
        case.update(
            url="https://example.com/",
            domain="example.com",
            site="Example",
            query="Extract the title",
            schema={"type": "object"},
            reference={"title": "Example"},
        )
    methods = {}
    for number, method in enumerate(model["participants"]):
        methods[method] = {
            "results": {
                cid: {
                    "accepted": index == 0 and number == 0,
                    "schema_valid": True,
                    "structured": index == 0,
                    "http_status": 200 if index == 0 else 503,
                    "elapsed_seconds": 1.25 + index,
                    "failure_stage": "navigation" if index else "",
                }
                for index, cid in enumerate(cases)
            },
            "page_all_correct": {"accepted": 0, "total": 1},
            "execution_policy": {"max_in_flight": 1},
            "physical_calls": 2,
            "retry_seconds": 0,
            "plan_sha256": model["evidence_runs"][number]["plan_sha256"],
        }
    frozen = tmp_path / "frozen-matrix.json"
    save_json(frozen, {"cases": cases, "methods": methods})
    monkeypatch.setattr(query_report, "verified_matrix", lambda *_: read_json(frozen))
    model["mode"] = "query-diagnostic"
    save_json(content, model)
    profile = home / "profile.json"
    instance = read_json(profile)
    instance["research_report"]["content"] = {
        "path": "content.json",
        "sha256": digest(content.read_bytes()),
    }
    save_json(profile, instance)
    output = tmp_path / "report"
    report.build(output, content, home=home, profile=profile, language="zh")
    report.check(output, profile=profile, home=home)
    return output, profile, home


def test_release_rejects_hidden_archived_leaderboard_row(synthetic_query_report):
    from copy import deepcopy

    from harness.web_extract import report
    from harness.web_extract.pipeline import digest, read_json, save_json

    previous, profile, home = synthetic_query_report
    frozen = previous.parent / "frozen-matrix.json"
    matrix = read_json(frozen)
    method = next(iter(matrix["methods"]))
    model = read_json(profile.parent / "content.json")
    matrix["dataset_edition"] = "v2.0"
    archived = deepcopy(matrix["methods"][method])
    archived["results"]["old-only"] = archived["results"].pop("case-2")
    archived["results"]["old-only"]["accepted"] = True
    archived["page_all_correct"]["accepted"] = 1
    matrix["leaderboard_reports"] = [{
        "dataset_edition": "v1.0",
        "methods": {"another-edition": archived},
        "labels": {"another-edition": "Another edition"},
        "prices": {"another-edition": model["prices"][method]},
    }]
    save_json(frozen, matrix)
    output = previous.parent / "extended-report"
    report.build(output, profile.parent / "content.json", home=home, profile=profile, language="zh")
    report.check(output, profile=profile, home=home)
    path = output / "zh/index.html"
    document = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    rows = document.select("[data-core-metrics] tbody tr")
    assert len(document.select("[data-core-metrics] table[data-rank-column]")) == 1
    assert len(rows) == len(matrix["methods"]) + 1
    row = rows[0]
    assert "Another edition" in row.get_text() and "v1.0" in row.get_text()
    assert [cell.text for cell in row.select("td")[1:5]] == [
        "2 / 2", "100.00%", "1 / 1", "1.750"
    ]
    assert all("v2.0" in other.get_text() for other in rows[1:])
    assert rows[1].select("td")[1].text == "1 / 2"
    row.decompose()
    path.write_text(str(document), encoding="utf-8")
    manifest = read_json(output / "report-manifest.json")
    manifest["files"]["zh/index.html"] = digest(path.read_bytes())
    save_json(output / "report-manifest.json", manifest)
    with pytest.raises(ValueError, match="comparison differs"):
        report.check(output, profile=profile, home=home)


@pytest.mark.parametrize("release", [False, True])
@pytest.mark.parametrize(
    "damage",
    [
        "query",
        "verdict",
        "http",
        "elapsed",
        "failure-stage",
        "method-label",
        "case-id",
        "missing-row",
        "duplicate-table",
    ],
)
def test_release_rejects_changed_result_table_even_with_refreshed_file_hashes(
    synthetic_query_report, damage, release
):
    from copy import deepcopy

    from harness.web_extract import report
    from harness.web_extract.pipeline import digest, read_json, save_json

    output, profile, home = synthetic_query_report
    path = output / "zh/results.html"
    document = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    table = document.select_one("[data-query-inventory]")
    rows = table.select("tbody tr")
    if damage == "duplicate-table":
        table.insert_after(deepcopy(table))
    elif damage == "missing-row":
        rows[0].decompose()
    elif damage == "method-label":
        table.select("thead th")[2].string = "Different method"
    else:
        row = rows[1] if damage == "failure-stage" else rows[0]
        column = 0 if damage == "case-id" else 1 if damage == "query" else 2
        cell = row.select("td")[column]
        if damage in ("case-id", "query"):
            cell.string = "different-identifier"
        else:
            before, after = {
                "verdict": ("正确", "未通过"),
                "http": ("200", "403"),
                "elapsed": ("1.25", "99.99"),
                "failure-stage": ("navigation", "extraction"),
            }[damage]
            assert before in cell.get_text()
            cell.string = cell.get_text().replace(before, after)
    path.write_text(str(document), encoding="utf-8")
    manifest_path = output / "report-manifest.json"
    manifest = read_json(manifest_path)
    manifest["files"]["zh/results.html"] = digest(path.read_bytes())
    save_json(manifest_path, manifest)
    with pytest.raises(ValueError, match="result table differs"):
        report.check(output, profile=profile, home=home, release=release)


def test_authority_rejects_swapped_labels_even_when_all_tables_and_hashes_match(
    synthetic_query_report,
):
    from harness.web_extract import report
    from harness.web_extract.pipeline import digest, read_json, save_json

    output, profile, home = synthetic_query_report
    manifest_path = output / "report-manifest.json"
    manifest = read_json(manifest_path)
    first, second = manifest["method_labels"]
    before, after = manifest["method_labels"][first], manifest["method_labels"][second]
    manifest["method_labels"][first], manifest["method_labels"][second] = after, before
    for path in output.rglob("*.html"):
        text = path.read_text(encoding="utf-8")
        text = (
            text.replace(before, "TEMP_LABEL").replace(after, before).replace("TEMP_LABEL", after)
        )
        path.write_text(text, encoding="utf-8")
        manifest["files"][path.relative_to(output).as_posix()] = digest(path.read_bytes())
    save_json(manifest_path, manifest)
    with pytest.raises(ValueError, match="method labels differ"):
        report.check(output, profile=profile, home=home, release=True)


def test_tied_query_accuracy_obeys_shared_method_name_order():
    from harness.web_extract.report import check_ranked_comparisons

    matrix = {
        "cases": {"one": {}},
        "methods": {
            method: {
                "results": {"one": {"accepted": False, "structured": False, "http_status": None}},
                "page_all_correct": {"accepted": 0, "total": 1},
            }
            for method in ("z", "a")
        },
    }
    document = BeautifulSoup(
        query_report.metric_table(matrix, {"z": "Zeta", "a": "Alpha"}), "html.parser"
    )
    check_ranked_comparisons(document)
    assert [cell.get_text(strip=True) for cell in document.select("tbody td:first-child")] == [
        "Alpha",
        "Zeta",
    ]


@pytest.mark.parametrize("damage", ["query", "schema", "reference", "remove-row"])
def test_query_dataset_release_gate_rejects_changed_tasks(synthetic_query_report, damage):
    from harness.web_extract import report
    from harness.web_extract.pipeline import digest, read_json, save_json

    output, profile, home = synthetic_query_report
    path = output / "zh/dataset.html"
    page = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    if damage == "remove-row":
        page.select_one("[data-dataset-inventory] tbody tr").decompose()
    else:
        page.select_one(
            "[data-query-" + ("text" if damage == "query" else damage) + "]"
        ).string = "changed"
    path.write_text(str(page), encoding="utf-8")
    manifest = read_json(output / "report-manifest.json")
    manifest["files"]["zh/dataset.html"] = digest(path.read_bytes())
    save_json(output / "report-manifest.json", manifest)
    with pytest.raises(ValueError, match="dataset inventory"):
        report.check(output, profile=profile, home=home)


def test_review_scope_requires_every_participant_and_valid_counts():
    model = {
        "result_reviews": {
            "one": {
                "status": "Reviewed",
                "reviewed": 2,
                "total": 2,
                "scope": "Known-verdict audit",
                "remaining": "Source scope",
            }
        }
    }
    methods = {"one": {"results": {"a": {}, "b": {}}}}
    with pytest.raises(ValueError, match="Invalid review"):
        query_report.review_table(model, {"one": "One"}, {"one": {"results": [{}] * 3}})
    assert "2 / 2" in query_report.review_table(model, {"one": "One"}, methods)
    with pytest.raises(ValueError, match="every participant"):
        query_report.review_table(model, {"one": "One", "two": "Two"}, methods)
    model["result_reviews"]["one"]["reviewed"] = 3
    with pytest.raises(ValueError, match="Invalid review"):
        query_report.review_table(model, {"one": "One"}, methods)


@pytest.mark.parametrize("field", ["query", "schema", "reference"])
def test_release_scans_task_content_even_with_refreshed_hash(synthetic_query_report, field):
    from harness.web_extract.pipeline import digest, read_json, save_json

    output, profile, home = synthetic_query_report
    path = output / query_report.DATA
    data = read_json(path)
    case = data["cases"]["case-1"]
    secret = "/Users/fixture/.config/private-input.txt"
    if field == "query":
        case[field] = secret
    else:
        case[field]["description"] = secret
    save_json(path, data)
    manifest_path = output / "report-manifest.json"
    manifest = read_json(manifest_path)
    manifest["files"][query_report.DATA] = digest(path.read_bytes())
    save_json(manifest_path, manifest)
    with pytest.raises(ValueError, match="Unsafe or changed query report file"):
        query_report.check(output, release=True)


def test_task_projection_is_verified_without_changing_original_scores(synthetic_query_report):
    from harness.web_extract import report
    from harness.web_extract.pipeline import read_json, save_json

    previous, profile, home = synthetic_query_report
    frozen = previous.parent / "frozen-matrix.json"
    matrix = read_json(frozen)
    matrix["cases"]["case-1"]["reference"] = {"api_key": "PRIVATE_CANARY"}
    save_json(frozen, matrix)
    output = previous.parent / "safe"
    report.build(output, profile.parent / "content.json", home=home, profile=profile, language="zh")
    report.check(output, profile=profile, home=home)
    public = read_json(output / query_report.DATA)
    assert public["methods"] == matrix["methods"]
    assert public["cases"]["case-1"]["reference"]["api_key"] == "[REDACTED]"
    assert read_json(frozen) == matrix
    assert all(b"PRIVATE_CANARY" not in p.read_bytes() for p in output.rglob("*") if p.is_file())
    matrix["cases"]["case-1"]["reference"]["api_key"] = "DIFFERENT_CANARY"
    save_json(frozen, matrix)
    with pytest.raises(ValueError, match="task public views differ"):
        report.check(output, profile=profile, home=home)

def test_query_review_can_be_folded_into_protocol(synthetic_query_report):
    from harness.web_extract import report
    from harness.web_extract.pipeline import digest, read_json, save_json

    previous, profile, home = synthetic_query_report
    assert (previous / "zh/review.html").is_file()
    content = profile.parent / "content.json"
    model = read_json(content)
    model["review_in_protocol"] = True
    model.setdefault("pages", {}).pop("review", None)
    model["pages"]["protocol"] = {"body": "<p>Machine scoring only.</p>"}
    save_json(content, model)
    instance = read_json(profile)
    instance["research_report"]["content"]["sha256"] = digest(content.read_bytes())
    save_json(profile, instance)
    output = previous.parent / "protocol-report"
    report.build(output, content, home=home, profile=profile, language="zh")
    report.check(output, profile=profile, home=home)
    assert not (output / "zh/review.html").exists()
    assert "Machine scoring only." in (output / "zh/protocol.html").read_text(encoding="utf-8")
    assert all(
        "review.html" not in page.read_text(encoding="utf-8") for page in output.rglob("*.html")
    )
    assert (previous / query_report.DATA).read_bytes() == (output / query_report.DATA).read_bytes()


def test_rate_card_must_be_bound_and_unavailable_is_not_linked():
    from harness.web_extract.report import link_quote

    url = "https://example.org/pricing"
    price = {"sources": [url], "rate_card": url + "#tokens"}
    link = BeautifulSoup(link_quote(price, "$2 · model"), "html.parser").a
    assert link["href"] == url + "#tokens" and link.text == "$2 · model"
    assert link_quote(price, "—") == "—"
    with pytest.raises(ValueError, match="Rate card"):
        link_quote({**price, "rate_card": "https://other.example/"}, "$2")


def test_failure_counts_partition_only_failures_and_bind_case_targets():
    from harness.web_extract.query_details import case_route, method_anchor

    rows = {"pass": {"accepted": True}, "miss": {"accepted": False}}
    matrix = {"cases": {"miss": {"query_id": "question"}}, "methods": {"one": {"results": rows}}}
    value = {
        "summary": rows["miss"],
        "actual_available": True,
        "actual": {"x": ""},
        "scoring": {"schema_valid": True},
        "raw_response": {"code": "SCRAPE_ALL_ENGINES_FAILED"},
    }
    details = {"miss": {"methods": {"one": value}}}
    group = {"label": "Empty", "note": "Checked", "cases": ["miss"]}
    audit = {"one": {"summary": "Checked", "groups": [group]}}
    html = query_report.failure_breakdown(matrix, {"one": "One"}, details, audit)
    soup = BeautifulSoup(html, "html.parser")
    assert soup.select_one("tbody td:nth-of-type(2)").text == "1"
    assert len(soup.select(".failure-count")) == 2
    assert "字段全空" in soup.select_one(".failure-count")["aria-label"]
    for button in soup.select(".failure-count"):
        panel = soup.find(id=button["popovertarget"])
        assert panel.a["href"] == case_route("miss") + ".html#" + method_anchor("one")
    for invalid in ([], ["pass"], ["miss", "miss"]):
        group["cases"] = invalid
        with pytest.raises(ValueError, match="partition"):
            query_report.failure_breakdown(matrix, {"one": "One"}, details, audit)


@pytest.mark.parametrize(
    "raw,reason",
    [
        ('{"error":{"type":"llm_failed"}}', "模型生成报错"),
        ('{"error":{"type":"fetch_failed"}}', "抓页报错"),
        ("<h1>502</h1>", "HTTP 502，无结构化答案"),
    ],
)
def test_failed_calls_use_evidence_before_http_status(raw, reason):
    value = {
        "summary": {"accepted": False, "failure_stage": "provider_response", "http_status": 502},
        "actual_available": True,
        "actual": None,
        "raw_response": raw,
    }
    assert query_report.failure_signal(value)[1] == reason
    value["actual_available"] = False
    assert query_report.failure_signal(value)[1] == "缺少可核对的原始答案"


def test_query_comparison_interaction():
    from harness.reporting.visual import browser_executable
    from harness.web_extract import report

    playwright = pytest.importorskip("playwright.sync_api")
    try:
        binary = browser_executable()
    except ValueError:
        pytest.skip("Install Chromium or set WEBSTONE_TEST_BROWSER_BINARY")
    labels = {"a": "First", "b": "Second", "c": "Third"}
    cases = {str(i): {"query_id": f"row{i}"} for i in range(3)}
    methods = {
        key: {
            "results": {
                cid: {
                    "accepted": cid != str(i),
                    "elapsed_seconds": 1,
                    "failure_stage": "fields",
                    "http_status": 200,
                }
                for cid in cases
            }
        }
        for i, key in enumerate(labels)
    }
    body = query_report.result_table({"methods": methods, "cases": cases}, labels)
    with playwright.sync_playwright() as engine:
        browser = engine.chromium.launch(executable_path=binary, headless=True)
        page = browser.new_page()
        page.set_content(body)
        page.add_script_tag(content=report.JS)
        page.locator("summary").click()
        page.locator("[data-comparison-baseline]").select_option("b")
        page.locator('input[value="a"]').check()
        assert page.locator("tbody tr:visible").count() == 2
        assert "2 / 3 题 · Second 对比 1 种方法" in page.locator("output").inner_text()
        assert page.locator("th").nth(2).inner_text().startswith("Second")
        page.locator('input[value="c"]').check()
        assert page.locator("tbody tr:visible").count() == 3
        page.locator("[data-comparison-relation]").select_option("comparison_only")
        assert page.locator("tbody tr:visible").get_attribute("data-case") == "1"
        page.locator("button[type=reset]").click()
        playwright.expect(page.locator("tbody tr:visible")).to_have_count(3)
        browser.close()


@pytest.mark.parametrize(
    "status,structured,expected",
    [(403, False, "page_status"), (200, False, "empty_values"), (403, True, "empty_values")],
)
def test_page_error_keeps_returned_field_evidence(status, structured, expected):
    value = {
        "summary": {
            "accepted": False,
            "failure_stage": "provider_response",
            "structured": structured,
            "http_status": 200,
        },
        "actual_available": True,
        "actual": {"name": ""},
        "scoring": {"schema_valid": True},
        "raw_response": {"headers": {}, "content": {}, "statusCode": status},
    }
    reason, label = query_report.failure_signal(value)
    assert reason == expected
    assert "字段全空" in label


@pytest.mark.parametrize(
    "response,group,reason",
    [
        ({"error": {"type": "insufficient_credits"}}, "请求受限", "账户额度不足"),
        (
            {"result": {"error": {"code": "ERR::SCRAPE::QUOTA_LIMIT_REACHED"}}},
            "请求受限",
            "账户额度不足",
        ),
        ({"code": "RATE_LIMIT_EXCEEDED"}, "请求受限", "请求限流"),
        ({"native": {"extracted_content": []}}, "环节未明", "提取记录列表为空"),
    ],
)
def test_failure_panel_groups_explicit_errors_and_retains_unknowns(response, group, reason):
    value = {
        "summary": {"accepted": False, "failure_stage": "provider_response"},
        "actual_available": True,
        "actual": None,
        "raw_response": response,
    }
    matrix = {
        "cases": {"case": {"query_id": "sample"}},
        "methods": {"one": {"results": {"case": value["summary"]}}},
    }
    html = query_report.failure_breakdown(
        matrix, {"one": "One"}, {"case": {"methods": {"one": value}}}, {}
    )
    soup = BeautifulSoup(html, "html.parser")
    assert group in soup.select_one(".failure-count")["aria-label"]
    assert reason in soup.select_one(".failure-panel").text
    assert soup.select_one("[data-failure-definition]")["popover"] == "manual"
    assert all(btn["data-definition"] for btn in soup.select("[data-failure-help]"))


@pytest.mark.parametrize("lang, prefix", [("zh", "约 "), ("en", "Est. ")])
def test_estimated_rate_cards_and_numeric_mixed_price_sorting(lang, prefix):
    from harness.web_extract import report

    url = "https://example.org/pricing"
    common = {"sources": [url], "rate_card": url, "verified_at": "2026-01-01",
              "terms": {lang: "Per thousand"}, "usd_per_1000": "Unavailable"}
    prices = {
        "direct": {**common, "usd_per_1000": "$10"},
        "range": {**common, "usd_per_1000_range": [2, 6], "estimate": True},
        "converted": {
            **common, "list_price_conversion": {
                "calls": 1000, "components": [{"quantity": 1, "usd_per_unit": 4}]
            },
            "cost_unavailable": {
                "population_cases": 1, "missing_cases": 1,
                "reason": {"zh": "无账单", "en": "No invoice"},
                "evidence": {"path": "cost.json", "sha256": "a" * 64},
            },
        },
        "missing": common,
    }
    accounts = BeautifulSoup(report.price_table(list(prices), prices, lang), "html.parser")
    links = accounts.select("a.rate-card")
    assert [a.text for a in links] == ["$10", prefix + "$2–6", "$4"]
    assert all(a["href"] == url for a in links)
    method = {
        "page_all_correct": {"accepted": 1, "total": 1},
        "results": {"q": {"accepted": True, "structured": True, "http_status": 200}},
    }
    matrix = {"methods": dict.fromkeys(prices, method)}
    html = query_report.metric_table(matrix, {m: m for m in prices}, prices)
    cells = BeautifulSoup(html, "html.parser").select("tbody td:nth-child(8)")
    quoted = {cell.text: float(cell["data-sort"]) for cell in cells if cell.a}
    assert quoted == {"$10": 10, "约 $2–6": 2, "$4": 4}
    missing = next(cell for cell in cells if cell.text == "Unavailable")
    assert not missing.a and not missing.get("data-sort")


def test_public_query_download_keeps_scores_and_discards_operational_data(tmp_path):
    import json

    from harness.web_extract.pipeline import digest
    from harness.web_extract.query_details import case_route

    name = f"public-evidence/query-details/{case_route('c')}.json"
    receipts = [{"path": name, "redactions": {}}]
    model = {"public_method_ids": {"private-service": "public"}, "restricted_case_ids": ["c"]}
    score = {"accepted": False, "elapsed_seconds": 1.25, "failure_stage": "provider_response"}
    matrix = {
        "cases": {"c": {"reference": "private-value"}},
        "methods": {"private-service": {
            "execution_policy": {"max_in_flight": 2, "backend": "private-service"},
            "results": {"c": score},
        }},
    }
    row = {
        "summary": score,
        "actual_available": True,
        "actual": None,
        "raw_response": {"error": {"type": "insufficient_credits", "debug": "private-log"}},
        "settings": {"endpoint": "private-host"},
        "scoring": {"accepted": False, "schema_errors": ["private-value"]},
        "review": {"protocol": "none", "coverage": {}, "diagnosis": "private-log"},
        "sources": [],
    }
    details = {"c": {"methods": {"private-service": row}}}
    _, board = query_report.public_query_view(model, matrix, details, receipts, tmp_path)
    raw = (tmp_path / name).read_bytes()
    public = json.loads(raw)["methods"]["public"]
    assert receipts[0]["published_sha256"] == digest(raw)
    assert public["summary"] == board["methods"]["public"]["results"]["c"] == score
    assert public["public_stage"] == "quota"
    assert "private-" not in json.dumps(board) and b"private-" not in raw
    assert matrix["cases"]["c"]["reference"] == "private-value"
    with pytest.raises(ValueError, match="uniquely"):
        query_report.public_query_view({**model, "public_method_ids": {}}, matrix, {}, [])


@pytest.mark.parametrize(
    "config",
    [
        {"public_method_ids": None},
        {"restricted_case_ids": ["case-1"]},
        {"restricted_case_ids": ["unknown"], "public_method_ids": {}},
        {"public_method_ids": {}},
    ],
)
def test_invalid_disclosure_fails_before_writing_query_files(synthetic_query_report, config):
    from harness.web_extract import report
    from harness.web_extract.pipeline import digest, read_json, save_json

    previous, profile, home = synthetic_query_report
    content = profile.parent / "content.json"
    save_json(content, {**read_json(content), **config})
    instance = read_json(profile)
    instance["research_report"]["content"]["sha256"] = digest(content.read_bytes())
    save_json(profile, instance)
    output = previous.parent / "invalid"
    with pytest.raises(ValueError, match="explicit mapping|Restricted cases|uniquely"):
        report.build(output, content, home=home, profile=profile, language="zh")
    assert not (output / "public-evidence").exists()
