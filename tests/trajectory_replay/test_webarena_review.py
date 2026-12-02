import hashlib
import json
from pathlib import Path

import pytest

from harness.environments.participants import bind_participant, participant_registry
from harness.trajectory_replay.webarena_review import (
    load_validated_failure_review,
    programmatic_failure,
)


def test_participant_identity_preserves_engine_and_rejects_ambiguous_legacy() -> None:
    methods = [{"id": "moli-old", "engine": "moli"}, {"id": "moli-fixed", "engine": "moli"}]
    registry = participant_registry(methods)
    row = {"participant_id": "moli-fixed", "engine": "moli"}
    assert bind_participant(row, registry) == row
    with pytest.raises(ValueError, match="ambiguous"):
        bind_participant({"engine": "moli"}, registry)
    with pytest.raises(ValueError, match="disagrees"):
        bind_participant({"participant_id": "moli-old", "engine": "chromium"}, registry)
    assert bind_participant({"engine": "moli"}, participant_registry(methods[:1])) == {
        "engine": "moli",
        "participant_id": "moli-old",
    }


def _write(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


@pytest.mark.parametrize("scope_ids", [[1], [1, 2], [1, 1], [3], []])
def test_review_reuses_only_explicit_unchanged_results_after_a_correction(
    tmp_path, scope_ids
) -> None:
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()
    unchanged = {"participant_id": "moli", "engine": "moli", "task_id": 1,
                 "status": "fail", "answer": "missing"}
    prior = _write(tmp_path / "prior.json", {
        "attempts": [unchanged, {"engine": "moli", "task_id": 2, "status": "pass"}],
    })
    results = _write(tmp_path / "results.json", {
        "engines": ["moli"],
        "attempts": [unchanged, {"engine": "moli", "task_id": 2, "status": "pass",
                                 "answer": "new execution"}],
    })
    revision = "retained-failure"
    review = _write(tmp_path / "review.json", {
        "schema": "lex_webarena_trajectory_replay_failure_review/1",
        "bindings": {"effective_results_sha256": digest(results)},
        "inherited_result_cohorts": [{"path": str(prior), "sha256": digest(prior),
                                      "scope": [{"engine": "moli", "task_id": i}
                                                for i in scope_ids]}],
        "review_revisions": [{"id": revision, "scope": [{"engine": "moli", "task_id": 1}],
                              "evidence_bindings": {"effective_results_sha256": digest(prior)}}],
        "coverage": {"failed_results": 1, "verified_results": 1},
        "cause_groups": [{"code": "missing", "label_en": "Missing answer",
                          "label_zh": "缺少答案", "responsibility": "browser",
                          "remediation_owner": "browser", "remediation_status": "open",
                          "results": [{"engine": "moli", "task_id": 1,
                                       "reason_en": "The answer is missing.",
                                       "reason_zh": "缺少答案。", "review_revision": revision}]}],
    })
    if scope_ids == [1]:
        assert set(load_validated_failure_review(results, review)["by_result"]) == {("moli", 1)}
    else:
        with pytest.raises(ValueError, match="inherited result cohort"):
            load_validated_failure_review(results, review)


@pytest.mark.parametrize(
    ("attempt", "expected"),
    [
        ({"error": "RuntimeError: step 7 failed: Click failed: target missing\n"},
         {"stage": "browser_tool_execution", "step": 7,
          "message": "Click failed: target missing"}),
        ({"failure_stage": "browser_session_setup",
          "error": "Traceback: login_context failed before trajectory execution"},
         {"stage": "browser_session_setup", "step": None,
          "message": "Traceback: login_context failed before trajectory execution"}),
        ({"failure_stage": "browser_session_setup",
          "error": (
              "Traceback (most recent call last):\n"
              '  File "remote_execution.py", line 322, in _run_task\n'
              "    source text from another checkout revision\n"
              "playwright._impl._errors.TimeoutError: Locator.click timed out\n"
              "Call log:\n  - element is outside of the viewport\n"
          )},
         {"stage": "browser_session_setup", "step": None,
          "message": "playwright._impl._errors.TimeoutError: Locator.click timed out\n"
                     "Call log:\n  - element is outside of the viewport"}),
    ],
    ids=["step-location", "setup-stage", "traceback-source-omitted"],
)
def test_programmatic_failure_keeps_location_separate_from_root_cause(attempt, expected) -> None:
    assert programmatic_failure({"process_status": "fail", **attempt}) == expected


def test_programmatic_failure_rejects_an_unknown_stage() -> None:
    with pytest.raises(ValueError, match="unsupported process failure stage"):
        programmatic_failure({"process_status": "fail", "failure_stage": "unknown_stage"})


@pytest.mark.parametrize("tamper", ["row", "digest", "symlink", "new-result"])
def test_append_methods_keeps_old_diagnostics_bound_to_unchanged_results(
    tmp_path: Path, tamper
) -> None:
    old_row = {"participant_id": "moli", "engine": "moli", "task_id": 1,
               "status": "fail", "binary_sha256": "a" * 64, "duration_ms": 10}
    prior = _write(tmp_path / "prior.json", {"attempts": [old_row]})
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()
    diagnostic = _write(tmp_path / "diagnostic.json", {
        "task_id": 1, "cohort_results_sha256": digest(prior),
        "binary_sha256": {"release": "a" * 64}, "observations": [{"method": "release"}],
    })
    results = _write(tmp_path / "results.json", {
        "engines": ["moli", "chromium"],
        "attempts": [old_row, {"engine": "chromium", "task_id": 1, "status": "pass"}],
    })
    payload = {
        "schema": "lex_webarena_trajectory_replay_failure_review/1",
        "bindings": {"effective_results_sha256": digest(results)},
        "inherited_result_cohorts": [{"path": str(prior), "sha256": digest(prior)}],
        "coverage": {"failed_results": 1, "verified_results": 1},
        "cause_groups": [
            {
                "code": "browser",
                "label_zh": "浏览器差异",
                "label_en": "Browser difference",
                "responsibility": "browser",
                "remediation_owner": "browser",
                "remediation_status": "open",
                "results": [
                    {
                        "participant_id": "moli",
                        "engine": "moli",
                        "task_id": 1,
                        "reason_zh": "目标不存在。",
                        "reason_en": "Target missing.",
                        "supplemental_diagnostic": {
                            "path": str(diagnostic),
                            "sha256": digest(diagnostic),
                        },
                    }
                ],
            }
        ],
    }
    review = _write(tmp_path / "review.json", payload)
    assert set(load_validated_failure_review(results, review)["by_result"]) == {("moli", 1)}
    changed = json.loads(results.read_text(encoding="utf-8"))
    if tamper == "row":
        changed["attempts"][0]["duration_ms"] = 11
    elif tamper == "digest":
        payload["inherited_result_cohorts"][0]["sha256"] = "0" * 64
    elif tamper == "symlink":
        link = tmp_path / "prior-link.json"
        link.symlink_to(prior)
        payload["inherited_result_cohorts"][0]["path"] = str(link)
    else:
        changed["attempts"][1]["status"] = "fail"
        source_review = payload["cause_groups"][0]["results"][0]
        payload["cause_groups"][0]["results"].append(
            {**source_review, "participant_id": "chromium", "engine": "chromium"}
        )
        payload["coverage"] = {"failed_results": 2, "verified_results": 2}
    _write(results, changed)
    payload["bindings"]["effective_results_sha256"] = digest(results)
    _write(review, payload)
    with pytest.raises(ValueError, match="inherited.*changed|not bound to the reviewed cohort"):
        load_validated_failure_review(results, review)


def test_review_requires_exact_hash_bound_failure_coverage(tmp_path: Path) -> None:
    results = _write(
        tmp_path / "results.json",
        {
            "engines": ["chromium", "moli"],
            "attempts": [
                {"engine": "chromium", "task_id": 1, "status": "pass"},
                {"engine": "moli", "task_id": 1, "status": "fail"},
            ],
        },
    )
    review = _write(
        tmp_path / "review.json",
        {
            "schema": "lex_webarena_trajectory_replay_failure_review/1",
            "bindings": {
                "effective_results_sha256": hashlib.sha256(results.read_bytes()).hexdigest()
            },
            "coverage": {"failed_results": 1, "verified_results": 1},
            "cause_groups": [
                {
                    "code": "browser",
                    "label_zh": "浏览器差异",
                    "label_en": "Browser difference",
                    "responsibility": "browser",
                    "remediation_owner": "browser",
                    "remediation_status": "open",
                    "results": [
                        {
                            "engine": "moli",
                            "task_id": 1,
                            "reason_zh": "目标不存在。",
                            "reason_en": "Target missing.",
                        }
                    ],
                }
            ],
        },
    )
    loaded = load_validated_failure_review(results, review)
    assert set(loaded["by_result"]) == {("moli", 1)}

    # An empty identity map used to pass the subset test. A diagnostic must
    # bind every observed method to a measured binary, including negative
    # controls where one browser's identity is absent or changed.
    result_payload = json.loads(results.read_text(encoding="utf-8"))
    result_payload["attempts"][1]["binary_sha256"] = "a" * 64
    _write(results, result_payload)
    payload = json.loads(review.read_text(encoding="utf-8"))
    payload["bindings"]["effective_results_sha256"] = hashlib.sha256(
        results.read_bytes()
    ).hexdigest()
    diagnostic = {
        "task_id": 1,
        "cohort_results_sha256": payload["bindings"]["effective_results_sha256"],
        "binary_sha256": {"release": "a" * 64},
        "observations": [{"method": "release"}],
    }
    evidence = tmp_path / "diagnostic.json"
    for identities, valid in [
        ({"release": "a" * 64}, True),
        ({}, False),
        ({"release": "b" * 64}, False),
        ({"other": "a" * 64}, False),
        ({"release": "a" * 64, "unobserved": "a" * 64}, False),
    ]:
        diagnostic["binary_sha256"] = identities
        _write(evidence, diagnostic)
        payload["cause_groups"][0]["results"][0]["supplemental_diagnostic"] = {
            "path": str(evidence.resolve()),
            "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
        }
        _write(review, payload)
        if valid:
            load_validated_failure_review(results, review)
        else:
            with pytest.raises(ValueError, match="browser identity differs"):
                load_validated_failure_review(results, review)
    del payload["cause_groups"][0]["results"][0]["supplemental_diagnostic"]
    _write(review, payload)

    payload = json.loads(review.read_text(encoding="utf-8"))
    payload["cause_groups"][0]["results"][0]["task_id"] = 2
    review.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="coverage mismatch"):
        load_validated_failure_review(results, review)


def test_review_evidence_paths_are_portable_below_the_data_home(tmp_path, monkeypatch) -> None:
    from harness.trajectory_replay.webarena_review import review_evidence_path

    monkeypatch.setenv("WEBSTONE_DATA_HOME", str(tmp_path))
    absolute = tmp_path / "elsewhere.json"
    assert review_evidence_path(absolute) == absolute
    assert review_evidence_path("evidence/run/a.json") == (
        tmp_path.resolve() / "evidence/run/a.json"
    )
    with pytest.raises(ValueError):
        review_evidence_path("../outside.json")


def test_relative_evidence_paths_load_through_the_review_and_report(tmp_path, monkeypatch) -> None:
    from harness.trajectory_replay.webarena_report import _load_artifact

    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    home = tmp_path / "data"
    (home / "evidence/run").mkdir(parents=True)
    monkeypatch.setenv("WEBSTONE_DATA_HOME", str(home))
    row = {"participant_id": "moli", "engine": "moli", "task_id": 1,
           "status": "fail", "binary_sha256": "a" * 64}
    prior = _write(home / "evidence/run/prior.json", {"attempts": [row]})
    data = {"task_id": 1, "cohort_results_sha256": digest(prior),
            "binary_sha256": {"release": "a" * 64}, "observations": [{"method": "release"}]}
    diagnostic = _write(home / "evidence/run/diagnostic.json", data)
    results = _write(tmp_path / "results.json", {"engines": ["moli"], "attempts": [row]})
    payload = {
        "schema": "lex_webarena_trajectory_replay_failure_review/1",
        "bindings": {"effective_results_sha256": digest(results)},
        "inherited_result_cohorts": [
            {"path": "evidence/run/prior.json", "sha256": digest(prior)}
        ],
        "coverage": {"failed_results": 1, "verified_results": 1},
        "cause_groups": [{
            "code": "browser", "label_zh": "浏览器差异", "label_en": "Browser difference",
            "responsibility": "browser", "remediation_owner": "browser",
            "remediation_status": "open",
            "results": [{
                "participant_id": "moli", "engine": "moli", "task_id": 1,
                "reason_zh": "目标不存在。", "reason_en": "Target missing.",
                "supplemental_diagnostic": {
                    "path": "evidence/run/diagnostic.json", "sha256": digest(diagnostic),
                },
            }],
        }],
    }
    review = _write(tmp_path / "review.json", payload)

    assert set(load_validated_failure_review(results, review)["by_result"]) == {("moli", 1)}
    assert _load_artifact(
        {"path": "evidence/run/diagnostic.json", "sha256": digest(diagnostic)}
    ) == data

    payload["cause_groups"][0]["results"][0]["supplemental_diagnostic"]["sha256"] = "0" * 64
    _write(review, payload)
    with pytest.raises(ValueError, match="supplemental diagnostic evidence"):
        load_validated_failure_review(results, review)
    payload["inherited_result_cohorts"][0]["path"] = "../outside.json"
    _write(review, payload)
    with pytest.raises(ValueError):
        load_validated_failure_review(results, review)
