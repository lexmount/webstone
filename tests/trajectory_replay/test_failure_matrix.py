from urllib.parse import parse_qs, urlsplit

import pytest
from bs4 import BeautifulSoup

from harness.trajectory_replay.failure_matrix import (
    browser_failure_profile,
    failure_category_matrix,
    failure_signature_cards,
)


def _row(method, task, code="", status="fail"):
    return dict(participant_id=method, task_id=task, status=status,
                cause_code=code, cause_zh=code + "中文" if code else "",
                cause_en=code + " English" if code else "",
                reason_zh=code + "原因" if code else "",
                reason_en=code + " reason" if code else "",
                key=f"{method}-{task}")


def test_failure_signatures_keep_only_three_leading_causes_and_link_to_analysis():
    methods = {"one": {"label": "One"}}
    rows = [_row("one", task, code) for task, code in enumerate(("a", "a", "b", "c", "d"))]
    soup = BeautifulSoup(
        failure_signature_cards(methods, rows, "zh", participants=("one",)),
        "html.parser",
    )
    assert len(soup.select('[data-method="one"] li:not(.failure-remainder)')) == 3
    assert soup.select_one(".failure-remainder strong").text == "1"
    assert soup.select_one("h2").text == "1 种方法的主要失败"
    assert soup.select_one(".section-heading>a").text == "查看 1 章详解"
    assert soup.select_one(".section-heading>a")["href"] == "interpretation.html#browser-diagnoses"


def test_failure_signature_copy_uses_registered_participant_count_in_english():
    methods = {"one": {"label": "Release one", "engine": "moli"},
               "two": {"label": "Release two", "engine": "moli"}}
    rows = [_row("one", 1, "a"), _row("two", 1, "b")]
    soup = BeautifulSoup(
        failure_signature_cards(
            methods, rows, "en", participants=("one", "two")
        ),
        "html.parser",
    )

    assert soup.select_one("h2").text == "Dominant failures in 2 methods"
    assert soup.select_one(".section-heading>a").text == "Read 2 method chapters"


def test_browser_profile_covers_every_reviewed_subtype_with_evidence():
    methods = {"one": {"label": "One"}}
    rows = [_row("one", 0, status="pass"), _row("one", 1, "a"), _row("one", 2, "b")]
    soup = BeautifulSoup(browser_failure_profile(methods, rows, "zh", "one"), "html.parser")
    assert {item["data-cause"] for item in soup.select(".failure-bars [data-cause]")} == {"a", "b"}
    assert {item["data-cause-detail"] for item in soup.select("[data-cause-detail]")} == {"a", "b"}
    assert {link["href"] for link in soup.select("[data-cause-detail] a")} == {
        "result/one-1.html", "result/one-2.html"
    }


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_chart_opens_each_groups_own_cases_across_methods(lang):
    methods = {key: {"label": key} for key in ("one", "two")}
    rows = [_row("one", 7, "a"), _row("one", 3, "a"), _row("one", 9, "b"),
            _row("two", 3, "a"), _row("two", 7, status="pass")]
    soup = BeautifulSoup("".join(browser_failure_profile(methods, rows, lang, key)
                                 for key in methods), "html.parser")
    for key in methods:
        profile = soup.find(attrs={"data-browser-failure-profile": key})
        for bar in profile.select(".failure-bars li"):
            target = bar.find("a")["href"].removeprefix("#")
            detail, = soup.find_all(id=target)
            expected = [row for row in rows if row["participant_id"] == key
                        and row["cause_code"] == bar["data-cause"]]
            assert int(bar.strong.text) == len(expected)
            assert sorted(a["href"] for a in detail.select("a")) == sorted(
                f'result/{row["key"]}.html' for row in expected)


def test_article_embedding_keeps_matrix_without_a_duplicate_section_heading():
    methods = {"one": {"label": "One"}}
    rows = [_row("one", 1, "zero_area_target_geometry")]
    regular = BeautifulSoup(failure_category_matrix(methods, rows, "en"), "html.parser")
    embedded = BeautifulSoup(
        failure_category_matrix(methods, rows, "en", embedded=True), "html.parser"
    )
    assert embedded.select_one("[data-failure-matrix]").name == "div"
    assert not embedded.select("h2, section")
    assert str(embedded.select_one("table")) == str(regular.select_one("table"))


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_matrix_counts_disjoint_families_and_links_to_existing_filters(lang):
    methods = {"baseline": {"label": "Baseline"}, "candidate": {"label": "Candidate"}}
    rows = [_row("baseline", i, status="pass") for i in range(3)] + [
        _row("candidate", 0, "zero_area_target_geometry"),
        _row("candidate", 1, "zero_width_forum_link"),
        _row("candidate", 2, "input_navigation_lifecycle"),
    ]
    soup = BeautifulSoup(failure_category_matrix(methods, rows, lang), "html.parser")
    assert len(soup.select('tbody tr[data-family="geometry"]')) == 2
    assert len(soup.select('tbody tr[data-family="interaction"]')) == 1
    for method, total in (("baseline", 0), ("candidate", 3)):
        row = soup.select_one(f'thead [data-method="{method}"]')
        cells = soup.select(f'tbody [data-method="{method}"]')
        assert sum(int(cell["data-count"]) for cell in cells) == total
        assert row.select_one("[data-failure-total]").text == f"{total} / 3"
    for link in soup.select("tbody a"):
        query = parse_qs(urlsplit(link["href"]).query)
        assert query["participant"] == ["candidate"]
        assert query["status"] == ["fail"]
        assert query["cause"][0].endswith("中文")
        assert urlsplit(link["href"]).fragment == "result-inventory"


def test_matrix_keeps_unknown_and_unreviewed_failures_in_denominator():
    rows = [_row("new", 1, "future_category"), _row("new", 2)]
    soup = BeautifulSoup(
        failure_category_matrix({"new": {"label": "New"}}, rows, "en"), "html.parser"
    )
    assert len(soup.select('tbody tr[data-family="other"]')) == 2
    assert soup.select_one("[data-failure-total]").text == "2 / 2"
    assert soup.select_one('tr[data-category="unreviewed"] td').text == "1"
    assert not soup.select_one('tr[data-category="unreviewed"] td a')


@pytest.mark.parametrize("rows, message", [
    ([_row("one", 1), _row("one", 1)], "duplicate"),
    ([_row("other", 1)], "unregistered"),
])
def test_matrix_rejects_ambiguous_populations(rows, message):
    with pytest.raises(ValueError, match=message):
        failure_category_matrix({"one": {"label": "One"}}, rows, "zh")


@pytest.mark.parametrize(
    "mutation", ["missing", "wrong-count", "wrong-target", "missing-cell", "wrong-total"]
)
def test_release_gate_rejects_broken_matrix(mutation):
    from harness.trajectory_replay.webarena_report_check import _check_failure_matrix

    rows = [_row("one", 1, "zero_area_target_geometry")]
    page = (
        failure_category_matrix({"one": {"label": "One"}}, rows, "en")
        + '<div id="result-inventory"></div>'
    )
    _check_failure_matrix(page, rows, ["one"])
    soup = BeautifulSoup(page, "html.parser")
    if mutation == "missing":
        soup.select_one("[data-failure-matrix]").decompose()
    elif mutation == "wrong-count":
        soup.select_one("[data-count]")["data-count"] = "0"
    elif mutation == "wrong-target":
        soup.select_one("tbody a")["href"] = "results.html?status=pass"
    elif mutation == "missing-cell":
        soup.select_one("[data-count]").decompose()
    else:
        soup.select_one("[data-failure-total]").string = "1 / 90"
    with pytest.raises(ValueError, match="failure"):
        _check_failure_matrix(str(soup), rows, ["one"])


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_many_failure_types_add_rows_without_widening_method_columns(lang):
    methods = {"baseline": {"label": "Baseline"}, "candidate": {"label": "Candidate"}}
    rows = [_row("baseline", i, status="pass") for i in range(130)]
    rows += [_row("candidate", i, f"cause-{i}") for i in range(130)]
    soup = BeautifulSoup(failure_category_matrix(methods, rows, lang), "html.parser")
    assert len(soup.select("thead tr")) == 1
    assert len(soup.select("thead th")) == 3
    assert len(soup.select("tbody tr[data-category]")) == 130
    assert all(len(row.select("td")) == 2 for row in soup.select("tbody tr"))
    assert len(soup.select("tbody a")) == 130
