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


def review_file(tmp_path, rows, decisions, *, version=2):
    proof = tmp_path / "source-proof.txt"
    proof.write_text("Retained target/alternative source evidence", encoding="utf-8")
    path = tmp_path / "review.json"
    path.write_text(json.dumps({"schema": f"webextract.source-review/{version}", "reviews": [
        {"call_sha256": source_scope.review_identity(row), "decision": decision,
         "reviewer": "source reviewer", "reason": "Evidence-specific source judgment",
         "evidence": [{"path": proof.name, "sha256": file_sha256(proof)}]}
        for row, decision in zip(rows, decisions, strict=True)
    ]}), encoding="utf-8")
    return path


@pytest.mark.parametrize("method", ["participant-a", "participant-b"])
def test_negative_source_review_blocks_scoring_without_changing_correct_json(
    tmp_path, monkeypatch, method,
):
    from harness.web_extract.pipeline import score_rows

    row = attempt(page() + page("https://other.example/article"))
    row["method"] = method
    original = copy.deepcopy(row)
    review = review_file(tmp_path, [row], ["not-target-supported"])

    def forbidden_adapter(*args):
        pytest.fail("A rejected source cannot enter content scoring")

    monkeypatch.setattr("harness.web_extract.benchmark_adapter.adapter", forbidden_adapter)
    with pytest.raises(source_scope.SourceReviewRejected, match="scoring blocked") as error:
        score_rows(None, {}, [row], [method], source_review=review)
    assert error.value.attempts == [{
        "method": method, "case_id": "synthetic", "decision": "not-target-supported",
        "reason": "Evidence-specific source judgment",
        "call_sha256": source_scope.review_identity(row),
    }]
    assert error.value.source_review["sha256"] == file_sha256(review)
    assert not error.value.pending
    assert row == original


def test_positive_review_after_extra_search_still_reaches_the_common_scorer(tmp_path, monkeypatch):
    from harness.web_extract.pipeline import score_rows

    row = attempt(page() + page("https://other.example/article"))
    review = review_file(tmp_path, [row], ["target-supported"])

    class ContentScorer:
        def prediction(self, actual, reference):
            assert actual is row
            return actual["response"]

        def score(self, truth, predictions):
            assert predictions == {"synthetic": {"value": "ok"}}
            return {"content_accepted": True}

    monkeypatch.setattr(
        "harness.web_extract.benchmark_adapter.adapter", lambda home: ContentScorer(),
    )
    assert score_rows(None, {"synthetic": {}}, [row], [row["method"]], source_review=review) == {
        "any-method": {"content_accepted": True},
    }


def test_explicit_uncertainty_is_pending_and_never_a_negative_judgment(tmp_path):
    row = attempt(page() + page("https://other.example/article"))
    review = review_file(tmp_path, [row], ["unresolved"])
    with pytest.raises(source_scope.SourceReviewRequired) as error:
        source_scope.require_verified([row], review)
    assert error.value.attempts[0]["decision"] == "unresolved"
    assert error.value.source_review["sha256"] == file_sha256(review)


@pytest.mark.parametrize("decision,exception", [
    ("not-target-supported", source_scope.SourceReviewRejected),
    ("unresolved", source_scope.SourceReviewRequired),
])
def test_review_can_override_an_automatic_readability_guess(tmp_path, decision, exception):
    row = attempt(page())
    assert row["source_check"]["status"] == "verified"
    review = review_file(tmp_path, [row], [decision])
    with pytest.raises(exception):
        source_scope.require_verified([row], review)


def test_negative_and_pending_attempts_are_both_retained_in_a_mixed_batch(tmp_path):
    rejected = attempt(page("https://other.example/article"))
    pending = attempt([])
    pending["case_id"] = "pending-case"
    review = review_file(tmp_path, [rejected, pending], ["not-target-supported", "unresolved"])
    with pytest.raises(source_scope.SourceReviewRejected) as error:
        source_scope.require_verified([rejected, pending], review)
    assert error.value.attempts[0]["case_id"] == "synthetic"
    assert error.value.pending[0]["case_id"] == "pending-case"


def test_negative_review_cannot_be_transferred_to_another_attempt_or_altered_proof(tmp_path):
    row = attempt(page("https://other.example/article"))
    review = review_file(tmp_path, [row], ["not-target-supported"])
    altered = copy.deepcopy(row)
    altered["response"] = {"value": "different"}
    with pytest.raises(ValueError):
        source_scope.require_verified([altered], review)
    (tmp_path / "source-proof.txt").write_text("changed source", encoding="utf-8")
    with pytest.raises(ValueError, match="evidence changed"):
        source_scope.require_verified([row], review)


def test_version_one_review_contract_cannot_silently_acquire_new_decisions(tmp_path):
    row = attempt(page("https://other.example/article"))
    review = review_file(tmp_path, [row], ["not-target-supported"], version=1)
    with pytest.raises(ValueError, match="unsupported source review decision"):
        source_scope.require_verified([row], review)


@pytest.mark.parametrize("key", ["decision", "reviews"])
def test_duplicate_review_fields_are_not_authority(tmp_path, key):
    row = attempt(page("https://other.example/article"))
    review = review_file(tmp_path, [row], ["target-supported"])
    text = review.read_text(encoding="utf-8")
    review.write_text(text.replace(f'"{key}":', f'"{key}": null, "{key}":', 1), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate"):
        source_scope.require_verified([row], review)
