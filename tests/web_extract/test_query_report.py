from bs4 import BeautifulSoup

from harness.reporting.presentation import check_presentation
from harness.web_extract import query_report


def test_query_comparison_ranks_exact_acceptance_and_keeps_transport_count():
    cases = {"one": {"page_id": "page"}, "two": {"page_id": "page"}}

    def method(accepted, statuses):
        return {
            "page_all_correct": {"accepted": 0, "total": 1},
            "results": {
                case: {"accepted": case in accepted, "structured": status == 200,
                       "http_status": status}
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
    labels = {"no-answer": "No correct answer", "accepted": "One correct answer"}
    document = BeautifulSoup(query_report.metric_table(matrix, labels), "html.parser")
    check_presentation(document)
    rows = [[cell.get_text(strip=True) for cell in row.select("td")]
            for row in document.select("tbody tr")]
    assert rows == [
        ["One correct answer", "1 / 2", "50.00%", "2", "0 / 1", "0"],
        ["No correct answer", "0 / 2", "0.00%", "1", "0 / 1", "1"],
    ]
    assert [cell.get_text(strip=True)
            for cell in document.select(".comparison-winner")] == ["50.00%"]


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
