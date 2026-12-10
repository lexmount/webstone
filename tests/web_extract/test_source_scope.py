"""Source qualification is distinct from content correctness and tool choice."""

import copy
import json

import pytest

from harness.record_io import file_sha256
from harness.web_extract import source_scope

TARGET = "https://target.example/page"


def page(url=TARGET, actual=None):
    return [
        {"type": "response_item", "payload": {"type": "custom_tool_call",
                                              "name": "exec", "call_id": "read:" + url}},
        {"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "kind": "web.search", "action": {"type": "openPage", "url": url},
            "results": [{"url": actual or url, "ref_id": "page"}],
        }}},
        {"type": "response_item", "payload": {"type": "custom_tool_call_output",
                                              "call_id": "read:" + url,
                                              "output": [{"text": ("\ue200cite\ue202page\ue201\n"
                                                                   "L0: Page content")}]}},
    ]


def attempt(rollout):
    return {"method": "any-method", "case_id": "synthetic", "response": {"value": "ok"},
            "request": {"fixture_url": TARGET, "source_policy": source_scope.POLICY},
            "source_evidence": {"policy": source_scope.POLICY, "target_url": TARGET,
                                "rollout": rollout},
            "source_check": source_scope.inspect(TARGET, rollout)}


def test_target_read_and_observed_redirect_are_not_tool_restrictions():
    source_scope.require_verified([attempt(page())])
    source_scope.require_verified([attempt(page(actual="https://canonical.example/page"))])


@pytest.mark.parametrize("extra", [
    page("https://target.example/another-article"),
    [{"type": "event_msg", "payload": {"type": "item_completed", "item": {
        "kind": "web.search", "action": {"type": "search"},
        "results": [{"url": "https://other.example/article"}],
    }}}],
    [{"type": "event_msg", "payload": {"type": "item_completed", "item": {
        "type": "Extension", "kind": "other.tool",
    }}}],
    [{"type": "event_msg", "payload": {"type": "item_completed", "item": {
        "type": "CommandExecution", "command": ["read-a-page-by-any-tool"],
    }}}],
])
def test_other_sources_and_unattributed_tools_require_review_not_content_failure(extra):
    row = attempt(page() + extra)
    original = copy.deepcopy(row)
    assert row["source_check"]["status"] == "review_required"
    with pytest.raises(ValueError, match="not scored as content failures"):
        source_scope.require_verified([row])
    assert row == original


def test_search_for_the_target_does_not_itself_fail_source_qualification():
    search = {"type": "event_msg", "payload": {"type": "item_completed", "item": {
        "kind": "web.search", "action": {"type": "search"}, "results": [{"url": TARGET}],
    }}}
    source_scope.require_verified([attempt([search] + page())])


def test_no_source_record_or_forged_target_cannot_claim_verified_extraction():
    row = attempt([])
    with pytest.raises(ValueError, match="source review required"):
        source_scope.require_verified([row])
    row = attempt(page())
    row["source_evidence"]["target_url"] = "https://another.example/page"
    with pytest.raises(ValueError, match="another target"):
        source_scope.require_verified([row])
    row = attempt(page())
    row["source_check"]["observations"] = []
    with pytest.raises(ValueError, match="differs from retained evidence"):
        source_scope.require_verified([row])


def test_explicit_source_review_is_bound_to_exact_attempt_and_retained_evidence(tmp_path):
    row = attempt(page() + page("https://other.example/article"))
    before = copy.deepcopy(row)
    capture = tmp_path / "target.html"
    capture.write_text("Independent source evidence for the explicit review", encoding="utf-8")
    review = tmp_path / "review.json"
    review.write_text(json.dumps({"schema": "webextract.source-review/1", "reviews": [{
        "call_sha256": source_scope.review_identity(row), "decision": "target-supported",
        "reviewer": "independent reviewer", "reason": "The extra read did not supply the answer",
        "evidence": [{"path": capture.name, "sha256": file_sha256(capture)}],
    }]}), encoding="utf-8")
    binding = source_scope.require_verified([row], review)
    assert binding["sha256"] == file_sha256(review) and row == before
    row["response"]["value"] = "changed answer"
    with pytest.raises(ValueError, match="source review required"):
        source_scope.require_verified([row], review)
    capture.write_text("changed source", encoding="utf-8")
    with pytest.raises(ValueError, match="evidence changed"):
        source_scope.require_verified([before], review)


def test_missing_declared_receipt_is_not_a_legacy_exemption():
    row = attempt(page())
    del row["source_evidence"]
    with pytest.raises(ValueError, match="evidence is missing"):
        source_scope.require_verified([row])
    source_scope.require_verified([{
        "method": "historical", "response": {"value": "ok"},
        "source_evidence": {"legacy_note": "An unrelated historical evidence field"},
    }])


def test_failed_transport_does_not_require_a_claim_of_source_success():
    row = attempt([])
    row.update(state="call_error", response=None)
    source_scope.require_verified([row])


def test_repaired_and_composed_views_cannot_bypass_the_shared_source_gate():
    from unittest.mock import patch

    from harness.web_extract.pipeline import score_rows

    row = attempt(page() + page("https://other.example/article"))
    with patch("harness.web_extract.benchmark_adapter.adapter") as adapter:
        with pytest.raises(ValueError, match="source review required"):
            score_rows(None, {}, [row], ["any-method"])
    adapter.assert_not_called()


def test_review_identity_keeps_execution_authority_and_ignores_derived_report_fields():
    row = attempt(page())
    identity = source_scope.review_identity(row)
    view = {**row, "physical_attempts": [row], "normalized_fields": {"value": "ok"}}
    assert source_scope.review_identity(view) == identity
    view["physical_attempt"] = 2
    assert source_scope.review_identity(view) != identity


def test_failed_target_read_cannot_borrow_an_orphan_or_other_call_output():
    retained = page()[:-1]
    for call in ["orphan", "different-call"]:
        unrelated = {"type": "response_item", "payload": {
            "type": "custom_tool_call_output", "call_id": call,
            "output": [{"text": "\ue200cite\ue202page\ue201\nL0: unrelated text"}],
        }}
        row = attempt(retained + [unrelated])
        assert row["source_check"]["status"] == "review_required"
        with pytest.raises(ValueError, match="source review required"):
            source_scope.require_verified([row])


@pytest.mark.parametrize("completed", [False, True])
def test_a_verified_target_does_not_hide_an_unattributed_later_read(completed):
    extra = [{"type": "response_item", "payload": {
        "type": "custom_tool_call", "name": "exec", "call_id": "unknown-read",
    }}]
    if completed:
        extra.append({"type": "response_item", "payload": {
            "type": "custom_tool_call_output", "call_id": "unknown-read",
            "output": "Other content without an attributable source",
        }})
    with pytest.raises(ValueError, match="source review required"):
        source_scope.require_verified([attempt(page() + extra)])
