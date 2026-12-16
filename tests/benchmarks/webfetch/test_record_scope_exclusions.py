from copy import deepcopy

import pytest

from lexbench_webfetch.metrics import task_passed
from lexbench_webfetch.scoring import score_attempt
from lexbench_webfetch.stable_tasks import validate_acceptance_contract

PRODUCTS = """<main>
<div><p>Desk lamp</p><p>$10</p></div>
<div><p>Reading chair</p><p>$40</p></div>
</main>"""
PROMOTIONS = """<aside class="trending">
<div><p>Monthly sales growth</p><p>$18</p></div>
<div><p>Monthly sales growth</p><p>$21</p></div>
</aside>"""


def product_case(exclusions):
    return {
        "url": "https://example.test/",
        "task_kind": "body",
        "acceptance_contract": {
            "version": 1,
            "schema": "product",
            "minimum_records": 2,
            "stable_text_anchors": [],
            "text_exclusions": exclusions,
        },
    }


def verdict(case, body, answer_format="html"):
    metrics = score_attempt(case, body.encode(), ok=True, metadata={"answer_format": answer_format})
    return task_passed(True, metrics, "body"), metrics["stable_task_errors"]


def test_record_scope_ignores_promotions_and_preserves_real_duplicate_checks():
    unscoped = product_case({"html_selectors": [".trending"]})
    case = deepcopy(unscoped)
    case["acceptance_contract"]["text_exclusions"]["apply_to_records"] = True
    assert verdict(unscoped, PRODUCTS + PROMOTIONS) == (False, ["duplicate_records"])
    assert verdict(case, PRODUCTS + PROMOTIONS) == (True, [])
    assert verdict(case, PRODUCTS + PRODUCTS + PROMOTIONS) == (False, ["duplicate_records"])
    assert verdict(case, PROMOTIONS) == (False, ["too_few_complete_records"])


def test_record_scope_can_exclude_text_blocks_in_plain_text():
    case = product_case({
        "text_patterns": [r"^Promo preview\n(?:[^\n]+\n\$[0-9]+\n?)+(?=\Z)"],
        "apply_to_records": True,
    })
    answer = "Desk lamp\n$10\n\nReading chair\n$40\n\nPromo preview\nTrend\n$10\nTrend\n$15"
    assert verdict(case, answer, "plain_text") == (True, [])
    assert verdict(case, answer.split("Promo preview")[1], "plain_text") == (
        False, ["duplicate_records", "too_few_complete_records"]
    )


@pytest.mark.parametrize("option", ["true", 1, None])
def test_record_scope_rejects_nonstrict_boolean(option):
    case = product_case({"html_selectors": [".trending"], "apply_to_records": option})
    with pytest.raises(ValueError):
        validate_acceptance_contract(case["acceptance_contract"])
