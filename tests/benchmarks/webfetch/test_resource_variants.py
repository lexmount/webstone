"""Distinct resource requirements may only share explicitly allowed variants."""

import pytest

from lexbench_webfetch.metrics import evaluate_resources

IMAGE = "https://upload.wikimedia.org/wikipedia/commons/thumb/a/ab/Test.jpg/{}px-Test.jpg"
SMALL, LARGE, EXTRA = [IMAGE.format(n) for n in (120, 480, 960)]


@pytest.mark.parametrize("images,variants,expected", [
    ([LARGE], None, False),
    ([SMALL, LARGE], None, True),
    ([SMALL, LARGE, EXTRA], None, False),
    ([LARGE], {"aliases": [LARGE]}, True),
    ([LARGE], {"url_patterns": [r"https://upload\.wikimedia\.org/wikipedia/commons/thumb/a/ab/Test\.jpg/(120|480)px-Test\.jpg"]}, True),
])
def test_image_sizes_follow_declared_requirements(images, variants, expected):
    required = [{"urls": [SMALL], **(variants or {})}]
    if variants is None:
        required.append({"urls": [LARGE]})
    result = evaluate_resources(
        "", {"images": images}, required, base_url="https://example.org/",
        output_contract={"candidate_scope": "image_answer_fields", "unexpected": "reject"},
    )
    assert result["resource_pass"] is expected
