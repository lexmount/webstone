import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from harness.record_io import canonical_json_sha256
from harness.reporting.privacy import TRAJECTORY_REPLAY
from harness.trajectory_replay.messages import report_text
from harness.trajectory_replay.report_inputs import bound_dataset_path
from harness.trajectory_replay.webarena_report import (
    VALIDITY_NOTICES,
    _clean,
    _copy_failure_screenshot,
    _detail_page,
    _legacy_retrieval_provenance,
    _load_artifact,
    _measured_validity_identity,
    _metrics_table,
    _outcome_metrics,
    _public_evidence,
    _reference_validity_by_task,
    _resource_table,
    _shell,
    _successful_distribution_table,
    _task_page,
    _unique_winners,
    _validated_planned_actions,
    _validity_notice,
    _validity_notice_html,
    _verdict_label,
    build_webarena_replay_report,
    require_all_reference_validity,
)
from harness.trajectory_replay.webarena_report_check import (
    _check_core_comparison,
    _check_english_localization,
    _check_formal_execution_scope,
    _check_legacy_retrieval_audit,
    _check_result_detail_semantics,
    _semantic_page_inventory,
)
from harness.trajectory_replay.webarena_report_check import (
    check as check_report,
)


def test_report_build_requires_hash_bound_corrected_dataset(tmp_path: Path) -> None:
    dataset = tmp_path / "corrected.json"
    dataset.write_text('{"trajectories": []}', encoding="utf-8")
    profile = {
        "dataset": {
            "path": str(dataset),
            "sha256": hashlib.sha256(dataset.read_bytes()).hexdigest(),
        }
    }
    assert bound_dataset_path(profile) == dataset
    with pytest.raises(ValueError, match="changed"):
        bound_dataset_path({"dataset": {**profile["dataset"], "sha256": "0" * 64}})
    with pytest.raises(ValueError, match="requires"):
        bound_dataset_path({})
    link = tmp_path / "link.json"
    link.symlink_to(dataset)
    with pytest.raises(ValueError, match="symlinked"):
        bound_dataset_path({"dataset": {"path": str(link), "sha256": profile["dataset"]["sha256"]}})


# One duration sample per fixture method: a measured zero, a missing key and a null.
STEP_DURATION_SAMPLES = ({"duration_ms": 0}, {}, {"duration_ms": None})


def build_replay_fixture(
    tmp_path: Path, monkeypatch, extra_methods=0, *, failed=False, step_samples=None,
    source_kind="authoritative_successful_browser_use_execution", review_scope=None,
    failed_stage=None,
):
    """Build the synthetic report.

    ``step_samples`` holds one duration sample per method, in method order. Giving
    it indexes each trace step so the result page aligns it with its planned action.
    """
    methods = [
        {"id": "chromium", "engine": "chromium", "label": "Chromium"},
        {"id": "moli-old", "engine": "moli", "label": "Moli 1.1.3"},
        {"id": "moli-fixed", "engine": "moli", "label": "Moli 1.1.7"},
    ]
    methods.extend({"id": f"moli-new-{i}", "engine": "moli", "label": f"Moli new {i}"}
                   for i in range(extra_methods))
    profile = {
        "methods": methods,
        "qualification": {"reference_engine": "chromium"},
        "measurement_notes": {
            "zh": "分批追加的耗时不用于推断源码提速。",
            "en": "Separate batches do not establish code-induced speedup.",
        },
        "execution": {
            "method_parallelism": 1,
            "task_parallelism": 1,
            "reset_before_every_task": False,
            "reset_before_every_method": True,
            "teardown_between_methods": True,
            "retry_failed_task": False,
            "site_stack": "self-hosted Rainbond WebArena app",
        },
    }
    if review_scope is not None:
        profile["independent_result_review_scope"] = review_scope
    actions = [{"action": "snapshot"}]
    attempts = [
        {"participant_id": method["id"], "engine": method["engine"],
         "task_id": 29, "status": "pass", "process_status": "pass",
         "evaluator_status": "pass", "action_count": 1,
         "completed_action_count": 1, "duration_ms": 100,
         "planned_actions": actions, "planned_actions_sha256": canonical_json_sha256(actions),
         "reference_validity": {"status": "valid"},
         "resource": {}, "evidence": {}}
        for method in methods
    ]
    if failed:
        attempts[1].update(status="fail", process_status="fail", evaluator_status="fail",
                           completed_action_count=0, error="Fixture action failed")
        if failed_stage is not None:
            attempts[1]["failure_stage"] = failed_stage
    for position, attempt in enumerate(attempts):
        trace = tmp_path / (attempt["participant_id"] + "-trace.json")
        step = {"action": "snapshot", "status": attempt["status"],
                "result": {"text": "Fixture snapshot"}, "error": attempt.get("error")}
        if step_samples is not None:
            step |= {"index": 1, "arguments": {"action": "snapshot"}, **step_samples[position]}
        trace.write_text(json.dumps([step]), encoding="utf-8")
        attempt["evidence"]["trace"] = {
            "path": str(trace), "sha256": hashlib.sha256(trace.read_bytes()).hexdigest(),
        }
    data = {"attempts": attempts, "physical_executions": attempts}
    monkeypatch.setattr(
        "harness.trajectory_replay.webarena_report.load_validated_failure_review",
        lambda *args, **kwargs: {"results": data, "by_result": {
            ("moli-old", 29): {
                "cause_group": {"code": "fixture", "label_zh": "合成动作失败",
                                "label_en": "Synthetic action failure",
                                "responsibility": "fixture", "remediation_owner": "fixture",
                                "remediation_status": "test_only"},
                "reason_zh": "合成测试中的动作错误", "reason_en": "Synthetic action error",
            }
        } if failed else {}},
    )
    files = {}
    for name, value in (
        ("profile.json", profile),
        ("dataset.json", {"trajectories": [{"task_id": 29,
            "task": {"intent": "Find a post", "sites": ["reddit"]},
            "tool_calls": actions,
            "source": {"kind": source_kind},
            "evaluation_input": {"task_type": "NAVIGATE"}}]}),
        ("results.json", data),
        ("review.json", {}),
    ):
        path = tmp_path / name
        path.write_text(json.dumps(value), encoding="utf-8")
        files[name] = path
    data["dataset_sha256"] = hashlib.sha256(files["dataset.json"].read_bytes()).hexdigest()
    frozen_task = json.loads(files["dataset.json"].read_text(encoding="utf-8"))["trajectories"][0]
    contract_sha256 = canonical_json_sha256({
        "task": frozen_task["task"], "evaluation_input": frozen_task["evaluation_input"],
    })
    for attempt in attempts:
        attempt["task_contract_sha256"] = contract_sha256
    files["results.json"].write_text(json.dumps(data), encoding="utf-8")
    output = tmp_path / "report"
    manifest = build_webarena_replay_report(
        results_path=files["results.json"], dataset_path=files["dataset.json"],
        review_path=None if review_scope == "none" else files["review.json"],
        profile_path=files["profile.json"],
        output_dir=output, language="en",
    )
    return output, manifest, methods, profile, data, attempts, files


@pytest.mark.parametrize(
    ("stage", "english", "chinese"),
    [
        ("failure_evidence_capture", "Failure evidence capture", "失败取证"),
        ("browser_cleanup", "Browser cleanup", "浏览器收尾"),
        ("task_timeout", "Whole-task deadline", "整题超时"),
        ("runner_execution", "Evaluation worker", "评测工作进程"),
    ],
)
def test_report_covers_supervised_failure_stages(tmp_path, monkeypatch, stage, english, chinese):
    output, _, _, _, _, _, files = build_replay_fixture(
        tmp_path, monkeypatch, failed=True, failed_stage=stage,
    )
    for prefix, label in (("en/", english), ("", chinese)):
        detail = (output / f"{prefix}result/moli-old-29.html").read_text(encoding="utf-8")
        assert label in detail
        assert "Fixture action failed" in detail
        results = (output / f"{prefix}results.html").read_text(encoding="utf-8")
        assert f'<option value="{stage}">{label}</option>' in results
        review = (output / f"{prefix}review.html").read_text(encoding="utf-8")
        assert f"{label}: 1" in review
    check_report(output, profile_path=files["profile.json"])


def test_home_keeps_core_table_before_detailed_measurement_notes(tmp_path, monkeypatch):
    output, _, _, profile, _, _, _ = build_replay_fixture(tmp_path, monkeypatch)
    for prefix, language in (("en/", "en"), ("", "zh")):
        soup = BeautifulSoup(
            (output / f"{prefix}index.html").read_text(encoding="utf-8"), "html.parser"
        )
        table = soup.select_one('[data-metric="core-pass"]').find_parent("table")
        note = soup.find("p", string=profile["measurement_notes"][language])
        assert note is not None
        assert table.find_next("p", class_="callout") == note


def test_programmatic_report_needs_no_reviewer_and_cannot_claim_review(tmp_path, monkeypatch):
    output, manifest, _, _, _, _, files = build_replay_fixture(
        tmp_path, monkeypatch, failed=True, review_scope="none")
    from harness.trajectory_replay.webarena_report_check import check

    assert manifest["reviewed_failures"] == 0
    assert manifest["failed_results"] == 1
    assert manifest["review_sha256"] is None
    assert "No result review was requested" in (output / "en/review.html").read_text(
        encoding="utf-8"
    )
    assert "Fixture action failed" in (output / "en/result/moli-old-29.html").read_text(
        encoding="utf-8"
    )
    check(output, profile_path=files["profile.json"])
    review_page = output / "en/review.html"
    original = review_page.read_text(encoding="utf-8")
    review_page.write_text(
        original.replace('data-reviewed="0"', 'data-reviewed="1"'), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="disclose its unreviewed"):
        check(output, profile_path=files["profile.json"])
    review_page.write_text(original, encoding="utf-8")
    path = output / "report-manifest.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    value["reviewed_failures"] = 1
    path.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(ValueError, match="review for every final failure"):
        check(output, profile_path=files["profile.json"])


def test_review_requirement_cannot_be_silently_downgraded(tmp_path, monkeypatch):
    output, _, _, profile, _, _, files = build_replay_fixture(
        tmp_path, monkeypatch, failed=True, review_scope="none")
    from harness.trajectory_replay.webarena_report_check import check
    from harness.trajectory_replay.webarena_review import selected_review_path

    with pytest.raises(ValueError, match="cannot include reviewed"):
        selected_review_path(profile, files["review.json"])
    profile["independent_result_review_scope"] = "machine_failures"
    files["profile.json"].write_text(json.dumps(profile), encoding="utf-8")
    with pytest.raises(ValueError):
        check(output, profile_path=files["profile.json"])
    assert selected_review_path(profile, None) is not None


def test_check_binds_the_renderer_not_the_entry_point(tmp_path, monkeypatch):
    output, *_ = build_replay_fixture(tmp_path, monkeypatch)
    path = output / "report-manifest.json"
    original = path.read_text(encoding="utf-8")
    for change, rejected in (
        ({"entrypoint": "scripts/build_webarena_replay_report.py"}, False),
        ({"renderer": "src/other/report.py"}, True),
        ({"track": "other"}, True),
    ):
        manifest = json.loads(original)
        manifest["template"].update(change)
        path.write_text(json.dumps(manifest), encoding="utf-8")
        if rejected:
            with pytest.raises(ValueError, match="bypasses the maintained trajectory-replay"):
                check_report(output)
        else:
            assert check_report(output)["html_pages"]


def test_complete_three_method_report_builds_one_unified_matrix(
    tmp_path: Path, monkeypatch
) -> None:
    extra_methods = 2
    output, manifest, methods, profile, data, attempts, files = build_replay_fixture(
        tmp_path, monkeypatch, extra_methods
    )
    assert manifest["primary_language"] == "en"
    assert manifest["entrypoint"] == "en/index.html"
    assert json.loads((output / "report-manifest.json").read_text(encoding="utf-8"))[
        "languages"
    ] == ["zh", "en"]
    invalid_profile = tmp_path / "reset-every-task-profile.json"
    invalid_profile.write_text(
        json.dumps(
            {
                **profile,
                "execution": {
                    **profile["execution"],
                    "reset_before_every_task": True,
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="common execution protocol"):
        build_webarena_replay_report(
            results_path=files["results.json"],
            dataset_path=files["dataset.json"],
            review_path=files["review.json"],
            profile_path=invalid_profile,
            output_dir=tmp_path / "invalid-report",
        )
    assert manifest["participants"] == [item["id"] for item in methods]
    assert manifest["browser_count"] == 2
    assert manifest["method_count"] == len(methods)
    assert manifest["logical_results"] == len(methods)
    assert manifest["routes"] == 24 + 2 * extra_methods
    environment_path = output / "environment.html"
    original_environment = environment_path.read_text(encoding="utf-8")
    environment_path.write_text(
        original_environment.replace("方法身份与修复序列", ""), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="method identity"):
        check_report(output)
    environment_path.write_text(original_environment, encoding="utf-8")
    assert not (output / "diagnostics.html").exists()
    assert check_report(output)["html_pages"] == 24 + 2 * extra_methods
    # Byte-identical links must not bypass the publication boundary.
    linked_report = tmp_path / "linked-report"
    linked_report.symlink_to(output, target_is_directory=True)
    with pytest.raises(ValueError, match="[Ss]ymlink"):
        check_report(linked_report)
    for relative in ("index.html", "report-manifest.json"):
        artifact = output / relative
        retained = tmp_path / (artifact.name + ".retained")
        artifact.rename(retained)
        artifact.symlink_to(retained)
        with pytest.raises(ValueError, match="[Ss]ymlink"):
            check_report(output)
        artifact.unlink()
        retained.rename(artifact)
    assert check_report(output)["html_pages"] == 24 + 2 * extra_methods
    home = output / "index.html"
    original_home = home.read_text(encoding="utf-8")
    home.write_text(original_home.replace(profile["measurement_notes"]["zh"], ""), encoding="utf-8")
    with pytest.raises(ValueError, match="measurement context"):
        check_report(output)
    home.write_text(original_home, encoding="utf-8")
    manifest = build_webarena_replay_report(
        results_path=files["results.json"], dataset_path=files["dataset.json"],
        review_path=files["review.json"], profile_path=files["profile.json"],
        output_dir=output,
    )
    assert manifest["languages"] == ["zh"]
    assert manifest["english_status"] == "not_generated"
    assert manifest["routes"] == 13 + extra_methods
    assert not (output / "en/results.html").exists()
    assert (
        '<a href="../en/index.html" hreflang="en"'
        in (output / "result/chromium-29.html").read_text(encoding="utf-8")
    )
    assert check_report(output)["html_pages"] == 13 + extra_methods
    manifest_path = output / "report-manifest.json"
    changed = json.loads(manifest_path.read_text(encoding="utf-8"))
    changed["browser_count"] += 1
    manifest_path.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(ValueError, match="complete manifest-declared"):
        check_report(output)
    changed["browser_count"] -= 1
    manifest_path.write_text(json.dumps(changed), encoding="utf-8")
    stale = output / "en/results.html"
    stale.write_text("stale English report", encoding="utf-8")
    with pytest.raises(ValueError, match="stale English"):
        check_report(output)
    stale.unlink()
    data["attempts"] = attempts[:-1]
    with pytest.raises(ValueError, match="complete participant-task matrix"):
        build_webarena_replay_report(
            results_path=files["results.json"], dataset_path=files["dataset.json"],
            review_path=files["review.json"], profile_path=files["profile.json"],
            output_dir=output,
        )
    assert (output / "index.html").is_file()


def test_method_specific_planned_actions_are_hash_bound() -> None:
    actions = [{"action": "click", "selector": "#submit"}]
    attempt = {
        "participant_id": "moli-fixed", "task_id": 29, "action_count": 1,
        "planned_actions": actions,
        "planned_actions_sha256": canonical_json_sha256(actions),
    }
    assert _validated_planned_actions(attempt) == actions
    with pytest.raises(ValueError, match="planned actions"):
        _validated_planned_actions({**attempt, "planned_actions": [{"action": "snapshot"}]})
    with pytest.raises(ValueError, match="planned actions"):
        _validated_planned_actions({**attempt, "action_count": 2})
    with pytest.raises(ValueError, match="planned actions"):
        _validated_planned_actions({**attempt, "planned_actions_sha256": "0" * 64})


def test_reference_validity_must_be_explicit_and_common_to_all_methods() -> None:
    rows = [
        {"participant_id": "chromium", "task_id": 243,
         "reference_validity": {"status": "unverifiable"}},
        {"participant_id": "moli", "task_id": 243,
         "reference_validity": {"status": "unverifiable"}},
    ]
    assert _reference_validity_by_task(rows) == {243: "unverifiable"}
    with pytest.raises(ValueError, match="missing"):
        _reference_validity_by_task([rows[0], {"participant_id": "moli", "task_id": 243}])
    with pytest.raises(ValueError, match="disagree"):
        _reference_validity_by_task(
            [rows[0], {**rows[1], "reference_validity": {"status": "valid"}}]
        )
    assert _verdict_label("fail", "unverified", "zh") == "官方失败；答案不可核验"


def test_formal_reference_validity_gate_requires_all_selected_tasks_for_all_methods() -> None:
    extra_methods = 2
    methods = [{"id": name, "engine": "chromium" if name == "chromium" else "moli"}
               for name in ("chromium", "moli-old", "moli-fixed")]
    methods.extend({"id": f"moli-new-{i}", "engine": "moli"} for i in range(extra_methods))
    profile = {"methods": methods, "task_selection": {"task_count": 90},
               "scoring": {"require_all_reference_validity": True}}
    dataset = {"trajectories": [{"task_id": task_id} for task_id in range(90)]}
    attempts = [
        {"participant_id": method["id"], "engine": method["engine"],
         "task_id": task_id, "reference_validity": {"status": "valid"}}
        for method in methods for task_id in range(90)
    ]
    results = {"attempts": attempts}
    require_all_reference_validity(profile, results, dataset)
    attempts[0]["reference_validity"]["status"] = "unverifiable"
    with pytest.raises(ValueError, match="disagree"):
        require_all_reference_validity(profile, results, dataset)
    for method_index in range(1, len(methods)):
        attempts[method_index * 90]["reference_validity"]["status"] = "unverifiable"
    with pytest.raises(ValueError, match="unverifiable tasks: \\[0\\]"):
        require_all_reference_validity(profile, results, dataset)
    diagnostic = {"methods": methods}
    require_all_reference_validity(diagnostic, results, dataset)
    attempts.pop()
    with pytest.raises(ValueError, match="every method-task result"):
        require_all_reference_validity(profile, results, dataset)


def test_formal_release_scope_accepts_any_complete_declared_split_size() -> None:
    _check_formal_execution_scope(
        {
            "formal_reference_validity": True,
            "task_count": 812,
            "site_reset_between_tasks": False,
        }
    )
    with pytest.raises(ValueError, match="method-reset task cohort"):
        _check_formal_execution_scope(
            {
                "formal_reference_validity": True,
                "task_count": 812,
                "site_reset_between_tasks": True,
            }
        )


def test_core_three_method_comparison_rejects_wrong_score_and_tie_highlight(tmp_path: Path) -> None:
    participants = ["chromium", "moli-old", "moli-fixed"]
    results = [
        {"participant_id": method, "task_id": task, "status": "pass", "semantic_status": "valid"}
        for method in participants for task in range(2)
    ]
    methods = [
        {"participant_id": method, "label": method,
         "valid_reference_passed": 2, "valid_reference_total": 2}
        for method in participants
    ]
    def row(method, count=2, marker=""):
        return (
            f'<tr><td>{method}</td><td data-metric="core-pass" '
            f'data-metric-direction="max" data-sort="{count}">{count}/2{marker}</td>'
            '<td>100%</td></tr>'
        )
    for directory in (tmp_path, tmp_path / "en"):
        directory.mkdir(exist_ok=True)
        (directory / "index.html").write_text(
            "".join(row(method) for method in participants), encoding="utf-8"
        )
    _check_core_comparison(tmp_path, {"methods": methods}, results, participants)
    (tmp_path / "en/index.html").write_text(
        row(participants[0], marker='<strong class="winner">Best</strong>')
        + "".join(row(method) for method in participants[1:]),
        encoding="utf-8"
    )
    with pytest.raises(ValueError, match="highlight"):
        _check_core_comparison(tmp_path, {"methods": methods}, results, participants)
    (tmp_path / "en/index.html").write_text(
        row(participants[0], count=1) + "".join(row(method) for method in participants[1:]),
        encoding="utf-8"
    )
    with pytest.raises(ValueError, match="core score"):
        _check_core_comparison(tmp_path, {"methods": methods}, results, participants)
    (tmp_path / "en/index.html").write_text(
        row(participants[0]).replace('</tr>',
                                    '<td data-metric="verifiable-pass">2/2</td></tr>')
        + "".join(row(method) for method in participants[1:]),
        encoding="utf-8"
    )
    with pytest.raises(ValueError, match="one core score"):
        _check_core_comparison(tmp_path, {"methods": methods}, results, participants)


def test_result_detail_gate_rejects_duplicate_summary_and_missing_failure_log() -> None:
    html = (
        '<div class="verdict-line fail"></div><section '
        'id="diagnosis">Exact timeout</section><section ''id="evidence"></section>'
    )
    evidence = {
        "programmatic_failure": {"stage": "browser_tool_execution", "message": "Exact timeout"},
        "trajectory": [{"index": 1, "result": "Exact timeout"}],
    }
    _check_result_detail_semantics(html, evidence, "fail")
    with pytest.raises(ValueError, match="duplicates or omits"):
        _check_result_detail_semantics(
            html + '<div class="verdict-line fail"></div>', evidence, "fail"
        )
    with pytest.raises(ValueError, match="exact error"):
        _check_result_detail_semantics(
            html.replace("Exact timeout", "generic error"), evidence, "fail"
        )
    with pytest.raises(ValueError, match="evaluation logs"):
        _check_result_detail_semantics(
            html,
            {"programmatic_failure": {"stage": "official_evaluation", "message": "Exact timeout"}},
            "fail",
        )
    _check_result_detail_semantics(
        html,
        {
            "programmatic_failure": {
                "stage": "browser_tool_execution",
                "step": None,
                "message": "Exact timeout",
            },
            "trajectory": [],
        },
        "fail",
    )
    with pytest.raises(ValueError, match="evaluation logs"):
        _check_result_detail_semantics(
            html,
            {
                "programmatic_failure": {
                    "stage": "browser_tool_execution",
                    "step": None,
                    "message": "Exact timeout",
                }
            },
            "fail",
        )


def _method(name: str, pass_rate: float, base: float) -> dict:
    metric = {"n": 90, "mean": base, "p50": base + 1, "p95": base + 2}
    return {
        "id": name,
        "label": name,
        "passed": int(pass_rate * 90),
        "valid_reference_passed": int(pass_rate * 88),
        "valid_reference_total": 88,
        "total": 90,
        "pass_rate": pass_rate,
        "duration": metric,
        "action_latency": metric,
        "cpu": metric,
        "memory": metric,
    }


def test_core_metrics_are_registry_driven_and_mark_only_unique_winners() -> None:
    from harness.reporting.presentation import check_presentation

    rendered = _metrics_table(
        [
            _method("Browser A", 1.0, 3.0),
            _method("Browser B", 0.8, 2.0),
            _method("Browser C", 0.8, 1.0),
        ],
        "en",
    )
    assert all(name in rendered for name in ("Browser A", "Browser B", "Browser C"))
    check_presentation(rendered)
    # Pass rate/count and per-action latency only; early exits can reduce
    # all-task duration/resources without doing comparable work.
    assert rendered.count(">Best</span>") == 6
    assert "End-to-end time, all tasks" in rendered
    assert "n=90" in rendered
    assert "median" not in rendered.lower()


def test_unavailable_resource_metrics_are_not_rendered_as_empty_comparisons() -> None:
    methods = [_method("Browser A", 1.0, 3.0), _method("Browser B", 0.8, 2.0)]
    for method in methods:
        for key in ("cpu", "memory", "memory_peak", "network_rx", "network_tx", "cpu_utilization"):
            method[key] = {"n": 0, "mean": None, "p50": None, "p95": None}
    rendered = _metrics_table(methods, "zh")
    assert "CPU 时间" not in rendered
    assert "平均内存" not in rendered
    assert "端到端耗时" in rendered and "单次动作耗时" in rendered
    assert _resource_table(methods, "zh") == ""


def test_legacy_retrieval_provenance_binds_every_browser_to_saved_answer(tmp_path) -> None:
    answer = {"task_type": "RETRIEVE", "status": "SUCCESS", "retrieved_data": ["value"]}
    seed = {"tasks": [{"task_id": 243, "canonical_candidate_id": "candidate",
                       "candidates": [{"id": "candidate", "recorded_response": answer}]}]}
    seed_path = tmp_path / "seeds.json"
    seed_path.write_text(json.dumps(seed), encoding="utf-8")
    results = {
        "source_seed_manifest": str(seed_path),
        "source_seed_manifest_sha256": hashlib.sha256(seed_path.read_bytes()).hexdigest(),
        "engines": ["chromium", "moli"],
        "attempts": [
            {"task_id": 243, "engine": browser,
             "evaluation_input_sha256": canonical_json_sha256(answer)}
            for browser in ("chromium", "moli")
        ],
    }
    dataset = {"trajectories": [
        {"task_id": 243, "evaluation_input": {"task_type": "RETRIEVE"}}
    ]}
    audit = _legacy_retrieval_provenance(results, dataset)
    assert audit["retrieval_tasks"] == 1
    assert audit["retrieval_results"] == audit["frozen_answer_matches"] == 2
    assert {row["browser"] for row in audit["results"]} == {"chromium", "moli"}

    results["attempts"][1]["evaluation_input_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="differs from frozen Agent answer"):
        _legacy_retrieval_provenance(results, dataset)
    results["attempts"][1]["evaluation_input_sha256"] = canonical_json_sha256(answer)
    results["attempts"].pop()
    with pytest.raises(ValueError, match="full browser-task matrix"):
        _legacy_retrieval_provenance(results, dataset)


def test_legacy_retrieval_provenance_rejects_changed_seed(tmp_path) -> None:
    seed_path = tmp_path / "seeds.json"
    seed_path.write_text('{"tasks": []}', encoding="utf-8")
    results = {"source_seed_manifest": str(seed_path),
               "source_seed_manifest_sha256": "0" * 64, "engines": [], "attempts": []}
    with pytest.raises(ValueError, match="hash mismatch"):
        _legacy_retrieval_provenance(results, {"trajectories": []})


@pytest.mark.parametrize("path_kind", ["absolute", "relative", "parent_link"])
def test_legacy_seed_requires_direct_absolute_evidence(tmp_path, monkeypatch, path_kind):
    root = tmp_path.resolve()
    directory = root / "evidence"
    directory.mkdir()
    source = directory / "seed.json"
    source.write_text('{"tasks": []}', encoding="utf-8")
    selected = source
    if path_kind == "relative":
        monkeypatch.chdir(root)
        selected = Path("evidence/seed.json")
    elif path_kind == "parent_link":
        (root / "linked").symlink_to(directory, target_is_directory=True)
        selected = root / "linked/seed.json"
    results = {"source_seed_manifest": str(selected),
               "source_seed_manifest_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
               "engines": [], "attempts": []}
    if path_kind == "absolute":
        assert _legacy_retrieval_provenance(results, {"trajectories": []})["retrieval_results"] == 0
    else:
        with pytest.raises(ValueError, match="absolute|symlink"):
            _legacy_retrieval_provenance(results, {"trajectories": []})


def test_legacy_retrieval_release_gate_rejects_missing_or_false_audit(tmp_path) -> None:
    zh = '<section class="callout historical-validity"></section>' \
         '<a href="data/legacy-retrieval-provenance.json">audit</a>'
    en = '<a href="../data/legacy-retrieval-provenance.json">audit</a>'
    with pytest.raises(ValueError, match="missing"):
        _check_legacy_retrieval_audit(tmp_path, zh, en)
    target = tmp_path / "data/legacy-retrieval-provenance.json"
    target.parent.mkdir()
    audit = {
        "schema": "trajectory_replay_legacy_retrieval_provenance/1",
        "retrieval_tasks": 37, "retrieval_results": 74, "frozen_answer_matches": 74,
        "results": [
            {"task_id": task_id, "browser": browser,
             "source": "frozen_agent_response_not_current_page_observation"}
            for task_id in range(1, 38)
            for browser in ("chromium", "moli")
        ],
    }
    target.write_text(json.dumps(audit), encoding="utf-8")
    _check_legacy_retrieval_audit(tmp_path, zh, en)
    audit["frozen_answer_matches"] = 73
    target.write_text(json.dumps(audit), encoding="utf-8")
    with pytest.raises(ValueError, match="incomplete"):
        _check_legacy_retrieval_audit(tmp_path, zh, en)
    audit["frozen_answer_matches"] = 74
    target.write_text(json.dumps(audit), encoding="utf-8")
    with pytest.raises(ValueError, match="not linked"):
        _check_legacy_retrieval_audit(tmp_path, zh, "<p>no audit link</p>")


def test_outcome_distributions_keep_failures_missing_and_real_zero() -> None:
    rows = [
        {"status": "pass", "duration_ms": 100, "resource": {"cpu_ms": 0, "memory_mean_bytes": 0}},
        {"status": "fail", "duration_ms": 900, "resource": {"cpu_ms": 80}},
        {"status": "fail", "duration_ms": 0, "resource": {"cpu_ms": None}},
        {"status": "pass", "duration_ms": 200},
        {"status": "fail", "duration_ms": None, "resource": {"available": False, "cpu_ms": 0}},
    ]
    all_calls = _outcome_metrics(rows)
    assert all_calls["duration"] == {
        "n": 4,
        "mean": 300,
        "p50": 100,
        "p95": 900,
        "population": 5,
        "missing": 1,
    }
    assert all_calls["cpu"]["n"] == 2
    assert all_calls["cpu"]["mean"] == 40
    assert all_calls["cpu"]["missing"] == 3
    assert all_calls["memory"]["mean"] == 0
    assert all_calls["memory"]["n"] == 1
    assert all_calls["network_rx"]["mean"] is None
    assert all_calls["network_rx"]["n"] == 0
    own_success = _outcome_metrics([row for row in rows if row["status"] == "pass"])
    assert own_success["duration"]["n"] == 2
    assert own_success["duration"]["mean"] == 150


def test_own_success_distributions_do_not_select_shared_pass_tasks() -> None:
    # The browsers have disjoint successes: no shared pass, but both task
    # populations remain in the primary distributions.
    methods = []
    for name, statuses in [("A", ["pass", "fail"]), ("B", ["fail", "pass"])]:
        rows = [
            {"task_id": i, "status": status, "duration_ms": i + 1}
            for i, status in enumerate(statuses)
        ]
        method = _method(name, 0.5, 1)
        method.update(_outcome_metrics(rows))
        method.update(
            passed=1,
            total=2,
            successful=_outcome_metrics([r for r in rows if r["status"] == "pass"]),
        )
        methods.append(method)
        assert method["duration"]["n"] == 2
    assert methods[0]["successful"]["duration"]["mean"] == 1
    assert methods[1]["successful"]["duration"]["mean"] == 2
    for lang in ("zh", "en"):
        rendered = _successful_distribution_table(methods, lang)
        assert "n=1/2" in rendered and "n=1/1" in rendered
        assert "CPU" not in rendered
        assert ("接收数据" if lang == "zh" else "Network received") not in rendered
        assert not BeautifulSoup(rendered, "html.parser").select(".winner, .comparison-winner")


def test_winners_require_complete_finite_participant_values_and_unique_best() -> None:
    assert _unique_winners([{"id": "a", "x": 0}, {"id": "b", "x": 1}], "x", higher=False) == {"a"}
    for other in (None, float("nan"), float("inf"), False, 0):
        assert not _unique_winners(
            [{"id": "a", "x": 0}, {"id": "b", "x": other}], "x", higher=False
        )
    assert not _unique_winners([{"id": "a", "x": 0}], "x", higher=False)


def test_english_release_gate_rejects_reader_facing_chinese(tmp_path: Path) -> None:
    page = tmp_path / "index.html"
    page.write_text(
        '<html><head><title>Replay</title></head><body><a title="Open">中文</a>'
        '<pre>{"evidence":"原样保留"}</pre></body></html>',
        encoding="utf-8",
    )
    _check_english_localization([page])

    page.write_text(
        "<html><head><title>Replay</title></head><body><p>未翻译正文</p></body></html>",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Chinese prose"):
        _check_english_localization([page])

    page.write_text(
        '<html><head><title>Replay</title></head><body><button aria-label="打开">Open</button>'
        "</body></html>",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="accessibility text"):
        _check_english_localization([page])


def test_release_gate_includes_fix_and_diagnostic_routes(tmp_path: Path) -> None:
    for relative in (
        "fix/one.html",
        "diagnostic/313.html",
        "en/fix/one.html",
        "en/diagnostic/313.html",
    ):
        page = tmp_path / relative
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text("<title>Fixture</title><p>Fixture</p>", encoding="utf-8")
    core, chinese_details, english_details = _semantic_page_inventory(
        tmp_path, ("fixes.html", "diagnostics.html")
    )
    assert {path.relative_to(tmp_path).as_posix() for path in core} == {
        "fixes.html",
        "diagnostics.html",
        "en/fixes.html",
        "en/diagnostics.html",
    }
    assert {path.relative_to(tmp_path).as_posix() for path in chinese_details} == {
        "fix/one.html",
        "diagnostic/313.html",
    }
    assert {path.relative_to(tmp_path).as_posix() for path in english_details} == {
        "en/fix/one.html",
        "en/diagnostic/313.html",
    }
    english_details[0].write_text("<title>Fixture</title><p>未翻译</p>", encoding="utf-8")
    with pytest.raises(ValueError, match="Chinese prose"):
        _check_english_localization(english_details)


def test_report_shell_localizes_chinese_title_and_footer() -> None:
    rendered = _shell(
        "zh", "index", "浏览器轨迹重放", {"lead": "<p>正文</p>"}, heading="浏览器轨迹重放"
    )
    assert '<main data-page-role="home">' in rendered and '<div data-slot="lead">' in rendered
    assert "<title>浏览器轨迹重放</title>" in rendered
    assert "WebArena-Verified 1.2.3 · 浏览器轨迹重放" in rendered
    assert "Browser Trajectory Replay</footer>" not in rendered
    detail = _shell(
        "zh", "results", "结果", {"inventory": "<p>内容</p>"}, heading="结果", depth=1,
        current_route="result/moli-29.html",
    )
    assert 'href="../en/result/moli-29.html"' in detail
    english = _shell(
        "en", "results", "Result", {"inventory": "<p>Content</p>"}, heading="Result", depth=1,
        current_route="result/moli-29.html",
    )
    assert 'href="../../result/moli-29.html"' in english


def test_report_shell_preserves_private_preview_resource_base() -> None:
    for depth, route, css, app in (
        (0, "index.html", "assets/report.css", "assets/app.js"),
        (1, "result/moli-29.html", "../assets/report.css", "../assets/app.js"),
    ):
        rendered = _shell("zh", "results", "结果", {"inventory": "<p>证据</p>"}, heading="结果",
                          depth=depth, current_route=route)
        page = BeautifulSoup(rendered, "html.parser")
        assert page.select_one('link[rel="stylesheet"]')["data-src"] == css
        assert page.select_one("script[data-report-app]")["data-src"] == app
        assert page.select_one('link[rel="stylesheet"]').get("href") is None
        assert page.select_one("script[data-report-app]").get("src") is None
        assert page.select_one("base") is None


def _legacy_identity() -> dict[str, str]:
    registry = json.loads(Path(VALIDITY_NOTICES).read_text(encoding="utf-8"))
    return registry["notices"][0]["measured_identity"]


def test_historical_validity_notice_is_hash_bound_and_bilingual() -> None:
    notice = _validity_notice(_legacy_identity())
    chinese = _validity_notice_html(notice, "zh")
    english = _validity_notice_html(notice, "en")
    assert "recorded_response" in chinese and "recorded_response" in english
    assert "Chromium 90/90" in english
    assert _validity_notice({**_legacy_identity(), "results_sha256": "0" * 64}) is None
    assert _validity_notice_html(None, "en") == ""


def test_validity_identity_uses_measured_profile_not_publication_profile(tmp_path: Path) -> None:
    results = {"profile_sha256": "a" * 64}
    results_path = tmp_path / "results.json"
    dataset_path = tmp_path / "dataset.json"
    publication_path = tmp_path / "current-profile.json"
    results_path.write_text(json.dumps(results), encoding="utf-8")
    dataset_path.write_text("{}", encoding="utf-8")
    publication_path.write_text('{"host":"old.example"}', encoding="utf-8")
    before = _measured_validity_identity(results, results_path, dataset_path)
    publication_path.write_text('{"host":"new.example","version":"new"}', encoding="utf-8")
    assert _measured_validity_identity(results, results_path, dataset_path) == before
    assert before["profile_sha256"] == "a" * 64
    changed_run = _measured_validity_identity(
        {"profile_sha256": "b" * 64}, results_path, dataset_path
    )
    assert changed_run != before
    assert _measured_validity_identity({}, results_path, dataset_path)["profile_sha256"] == ""




def test_replay_task_and_result_have_connected_drilldown() -> None:
    task = {
        "task_id": 29,
        "task": {"intent": "Find the latest post", "sites": ["reddit"]},
        "source": {"kind": "expert_repair_spec"},
        "tool_calls": [{"action": "click", "selector": "#latest"}],
        "evaluation_input": {"task_type": "RETRIEVE", "status": "SUCCESS"},
    }
    peers = [
        {
            "engine": "chromium",
            "participant_id": "chromium",
            "browser": "Chromium",
            "task_id": 29,
            "status": "pass",
            "completed_actions": 1,
            "action_count": 1,
        },
        {
            "engine": "moli",
            "participant_id": "moli",
            "browser": "Moli",
            "task_id": 29,
            "status": "fail",
            "completed_actions": 0,
            "action_count": 1,
        },
        {
            "engine": "moli",
            "participant_id": "moli-fixed",
            "browser": "Moli fixed",
            "task_id": 29,
            "status": "pass",
            "completed_actions": 2,
            "action_count": 2,
            "detail_url": "diagnostic/29.html",
        },
    ]
    task_html = _task_page("zh", task, peers)
    assert 'href="../result/moli-29.html#diagnosis"' in task_html
    assert 'href="../result/chromium-29.html#trajectory"' in task_html
    assert 'href="../diagnostic/29.html#trajectory"' in task_html
    assert 'href="../en/task/29.html"' in task_html

    attempt = {
        "engine": "moli",
        "participant_id": "moli",
        "task_id": 29,
        "status": "fail",
        "completed_action_count": 0,
        "action_count": 1,
        "duration_ms": 1200,
        "resource": {"cpu_ms": 100, "memory_mean_bytes": 10_000_000},
        "planned_actions": task["tool_calls"],
    }
    evidence = {
        "programmatic_failure": {
            "stage": "browser_tool_execution",
            "step": 1,
            "message": "Click failed: timed out",
        },
        "review": {
            "label_zh": "目标不可操作",
            "label_en": "Target not actionable",
            "reason_zh": "目标没有出现",
            "reason_en": "Target did not appear",
            "remediation_owner": "Browser",
            "remediation_status": "open",
            "remediation_owner_zh": "浏览器实现",
            "remediation_owner_en": "Browser implementation",
            "remediation_status_zh": "保留本轮结果",
            "remediation_status_en": "Results retained",
        },
        "trajectory": [
            {
                "index": 1,
                "arguments": {"action": "click", "selector": "#latest"},
                "duration_ms": 1000,
                "status": "error",
                "result": "Click failed: timed out\nCall log: #latest",
            }
        ],
        "screenshot": None,
    }
    detail = _detail_page("zh", attempt, task, {"label": "Moli"}, evidence, peers)
    assert 'id="step-1"' in detail
    assert 'href="#step-1"' in detail
    assert 'data-open-step="1"' in detail
    assert 'data-standard-url="../data/trajectory/moli-29.json"' in detail
    assert 'data-evidence-url="../data/evidence/moli-29.json"' in detail
    assert "Call log: #latest" not in detail  # Full logs load only when a step is opened.
    assert 'href="../diagnostic/29.html"' in detail
    assert "目标没有出现" in detail
    assert "浏览器实现" in detail and "保留本轮结果" in detail
    english = _detail_page("en", attempt, task, {"label": "Moli"}, evidence, peers)
    assert "Browser implementation" in english and "Results retained" in english
    assert "浏览器实现" not in english
    assert 'href="../task/29.html"' in detail
    assert 'href="../evidence-viewer.html?file=data/evidence/moli-29.json"' in detail


@pytest.mark.parametrize("stage", ["browser_tool_execution", "task_timeout"])
def test_detail_page_preserves_task_timeout_with_unknown_active_action(stage) -> None:
    task = {
        "task_id": 90,
        "task": {"intent": "Open the route", "sites": ["map"]},
        "tool_calls": [{"action": "navigate", "url": "https://example.test"}],
    }
    attempt = {
        "engine": "obscura",
        "participant_id": "obscura-0.2.3",
        "task_id": 90,
        "status": "fail",
        "completed_action_count": 0,
        "action_count": 1,
        "duration_ms": 590_000,
        "resource": {},
        "planned_actions": task["tool_calls"],
    }
    evidence = {
        "programmatic_failure": {
            "stage": stage,
            "step": None,
            "trigger_step": None,
            "message": "browser stopped responding",
        },
        "review": {
            "label_zh": "浏览器运行时无响应",
            "label_en": "Browser runtime became unresponsive",
            "reason_zh": "活动动作边界未记录",
            "reason_en": "The active action boundary was not recorded",
            "remediation_owner": "Obscura",
            "remediation_status": "recorded",
        },
        "trajectory": [
            {
                "index": None,
                "action": "task_timeout",
                "arguments": {},
                "status": "fail",
                "duration_ms": 590_000,
                "error": "browser stopped responding",
            }
        ],
        "screenshot": None,
    }

    detail = _detail_page("zh", attempt, task, {"label": "Obscura 0.2.3"}, evidence, [])

    assert "活动动作未记录" in detail
    assert "查看已保存轨迹证据" in detail
    assert 'id="step-1"' in detail


@pytest.mark.parametrize(
    ("samples", "rendered_time", "rendered_cpu"),
    [
        ({"resource": None}, None, None),
        ({"duration_ms": None, "resource": {"cpu_ms": None}}, None, None),
        ({"duration_ms": 0, "resource": {"cpu_ms": 0}}, "0.0", "0.0"),
        ({"duration_ms": 1500, "resource": {"cpu_ms": 2500}}, "1.5", "2.5"),
    ],
)
def test_detail_page_shows_absent_timing_as_dash_and_real_zero_as_zero(
    samples, rendered_time, rendered_cpu
) -> None:
    lang = "zh"
    task = {
        "task_id": 90,
        "task": {"intent": "Open the route", "sites": ["map"]},
        "tool_calls": [{"action": "navigate", "url": "https://example.test"}],
    }
    attempt = {
        "engine": "chromium",
        "participant_id": "chromium",
        "task_id": 90,
        "status": "pass",
        "completed_action_count": 1,
        "action_count": 1,
        "planned_actions": task["tool_calls"],
        **samples,
    }
    evidence = {
        "programmatic_failure": {"stage": "pass", "step": None, "message": ""},
        "trajectory": [],
        "screenshot": None,
    }

    detail = _detail_page(lang, attempt, task, {"label": "Chromium"}, evidence, [])

    t = report_text(lang)
    unit = {"en": "s", "zh": "秒"}[lang]
    for label, seconds in (
        (t("metric.end_to_end_time", "End-to-end time"), rendered_time),
        (t("metric.cpu_time", "CPU time"), rendered_cpu),
    ):
        value = "—" if seconds is None else f"{seconds} {unit}"
        assert f"<div><span>{label}</span><strong>{value}</strong></div>" in detail


def _step_duration(detail: str) -> str:
    """Return the duration shown beside the step's actual execution."""
    return BeautifulSoup(detail, "html.parser").select_one(
        "#step-1 .aligned-actual-head span:last-child"
    ).get_text()


@pytest.mark.parametrize(
    ("trajectory", "rendered"),
    [
        ([{"index": 1}], "—"),
        ([{"index": 1, "duration_ms": None}], "—"),
        ([{"index": 1, "duration_ms": 0}], "0.00 s"),
        ([{"index": 1, "duration_ms": 1234}], "1.23 s"),
        ([], "—"),
    ],
    ids=["missing", "null", "measured-zero", "measured", "not-executed"],
)
def test_step_shows_absent_duration_as_dash_and_real_zero_as_zero(trajectory, rendered) -> None:
    lang = "zh"
    task = {
        "task_id": 90,
        "task": {"intent": "Open the route", "sites": ["map"]},
        "tool_calls": [{"action": "navigate", "url": "https://example.test"}],
    }
    attempt = {
        "engine": "chromium",
        "participant_id": "chromium",
        "task_id": 90,
        "status": "pass",
        "completed_action_count": 1,
        "action_count": 1,
        "duration_ms": 100,
        "planned_actions": task["tool_calls"],
    }
    evidence = {
        "programmatic_failure": {"stage": "pass", "step": None, "message": ""},
        "trajectory": trajectory,
        "screenshot": None,
    }

    detail = _detail_page(lang, attempt, task, {"label": "Chromium"}, evidence, [])

    assert _step_duration(detail) == rendered


# Runs the report's own script against a minimal DOM and opens step 1's dialog.
STEP_DIALOG_DRIVER = """
const payload=PAYLOAD;
const slots={};
const dialog={
  dataset:{evidenceUrl:'evidence',standardUrl:'standard'},open:false,
  querySelector:selector=>slots[selector]??={textContent:'',hidden:false,addEventListener(){}},
  addEventListener(){},showModal(){this.open=true},
};
let openStep;
const elements={
  '#step-dialog':dialog,
  '#trajectory':{addEventListener:(_type,listener)=>{openStep=listener}},
};
global.document={
  documentElement:{lang:payload.lang,dataset:{}},
  querySelector:selector=>elements[selector]??null,
  querySelectorAll:()=>[],
  addEventListener(){},
};
global.localStorage={getItem:()=>null};
global.fetch=async name=>({ok:true,json:async()=>payload[name]});
REPORT_SCRIPT
openStep({target:{closest:()=>({dataset:{openStep:'1'}})}}).then(()=>{
  console.log(slots['[data-step-status]'].textContent);
}).catch(error=>{console.error(error);process.exitCode=1});
"""


def _step_dialog_status(output: Path, edition: Path, method: str) -> str:
    """Open step 1's dialog with the built page's script and evidence; return its status."""
    node = shutil.which("node")
    assert node, "Node is required to execute the report's step dialog"
    page = edition / "result" / f"{method}-29.html"
    soup = BeautifulSoup(page.read_text(encoding="utf-8"), "html.parser")
    dialog = soup.select_one("#step-dialog")
    payload = {
        "lang": soup.html["lang"],
        "evidence": json.loads(
            (page.parent / dialog["data-evidence-url"]).read_text(encoding="utf-8")),
        "standard": json.loads(
            (page.parent / dialog["data-standard-url"]).read_text(encoding="utf-8")),
    }
    script = (output / "assets" / "app.js").read_text(encoding="utf-8")
    harness = STEP_DIALOG_DRIVER.replace("PAYLOAD", json.dumps(payload)).replace(
        "REPORT_SCRIPT", script
    )
    result = subprocess.run([node, "-e", harness], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_step_dialog_keeps_absent_and_zero_durations_apart(tmp_path: Path, monkeypatch) -> None:
    output, *_ = build_replay_fixture(tmp_path, monkeypatch, step_samples=STEP_DURATION_SAMPLES)

    edition = output / "en"
    assert _step_dialog_status(output, edition, "chromium") == "Actual status: pass · 0.00 s"
    assert _step_dialog_status(output, edition, "moli-old") == "Actual status: pass · —"


def test_unexecuted_qualified_step_stays_visible_and_is_not_called_an_action_error() -> None:
    task = {
        "task_id": 29,
        "task": {"intent": "Find the latest post", "sites": ["reddit"]},
        "tool_calls": [
            {"action": "click", "selector": "#latest"},
            {"action": "snapshot"},
        ],
    }
    attempt = {
        "engine": "moli",
        "participant_id": "moli",
        "task_id": 29,
        "status": "fail",
        "completed_action_count": 0,
        "action_count": 2,
        "duration_ms": 1200,
        "planned_actions": task["tool_calls"],
    }
    evidence = {
        "programmatic_failure": {
            "stage": "browser_tool_execution",
            "step": 1,
            "message": "Timed out",
        },
        "review": None,
        "trajectory": [
            {"index": 1, "arguments": {"action": "click"}, "status": "error", "result": "Timed out"}
        ],
        "screenshot": None,
    }
    detail = _detail_page("zh", attempt, task, {"label": "Moli"}, evidence, [])
    assert 'id="step-2"' in detail
    assert 'data-open-step="2"' in detail
    assert "未执行" in detail
    assert detail.count('class="aligned-step failed-step"') == 1


def test_report_removes_macos_and_linux_local_paths() -> None:
    for path in (
        "/Users/example/run/trace.json",
        "/home/runner/work/trace.json",
        "/root/work/trace.json",
        "/private/tmp/run/trace.json",
        "/var/lib/docker/trace.json",
        "/opt/hostedtoolcache/trace.json",
    ):
        assert _clean(f"failure at {path}") == "failure at [local path removed]"


def test_public_evidence_return_value_is_the_same_sanitized_value_written_to_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace = tmp_path / "trace.json"
    trace.write_text('[{"index": 1, "status": "fail"}]', encoding="utf-8")
    attempt = {
        "participant_id": "browser",
        "engine": "browser",
        "task_id": 1,
        "status": "fail",
        "action_count": 1,
        "completed_action_count": 0,
        "duration_ms": 1,
        "error": "failure at /Users/example/private/run.py",
        "evidence": {
            "trace": {
                "path": str(trace),
                "sha256": hashlib.sha256(trace.read_bytes()).hexdigest(),
            }
        },
    }
    monkeypatch.setattr(
        "harness.trajectory_replay.webarena_report.programmatic_failure",
        lambda _: {
            "stage": "browser_tool_execution",
            "step": 1,
            "message": "failure at /Users/example/private/run.py",
        },
    )

    public = _public_evidence(attempt, None, tmp_path)
    written = json.loads(
        (tmp_path / "data/evidence/browser-1.json").read_text(encoding="utf-8")
    )

    assert public == written
    assert public["programmatic_failure"]["message"] == "failure at [local path removed]"
    assert public["programmatic_failure"]["step"] == 1


def test_report_preserves_web_routes_that_resemble_linux_paths() -> None:
    actions = [
        {
            "action": "navigate",
            "url": "https://gitlab.example.test/root/project/-/issues",
        }
    ]
    attempt = {
        "participant_id": "moli",
        "task_id": 317,
        "action_count": 1,
        "planned_actions": actions,
        "planned_actions_sha256": canonical_json_sha256(actions),
    }

    assert _clean(actions) == actions
    assert _validated_planned_actions(attempt) == actions


def test_release_path_gate_ignores_web_routes_but_detects_machine_paths() -> None:
    assert not TRAJECTORY_REPLAY.found(
        "https://gitlab.example.test/root/project/-/issues"
    )
    assert TRAJECTORY_REPLAY.found(
        "opened /root/private/result.json from https://example.test/root/public"
    )


def test_report_does_not_redact_secret_like_substrings_inside_words() -> None:
    product = "https://shop.example.test/task-chairhome-office-chair.html"

    assert _clean(product) == product
    assert _clean("token=sk-secret_value_123456") == "token=[secret removed]"


def test_report_rejects_symlinked_evidence_parent(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence.json"
    evidence.write_text("{}", encoding="utf-8")
    linked_parent = tmp_path / "linked-parent"
    linked_parent.symlink_to(tmp_path, target_is_directory=True)
    ref = {
        "path": str(linked_parent / evidence.name),
        "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
    }
    with pytest.raises(ValueError, match="missing or changed"):
        _load_artifact(ref)
    with pytest.raises(ValueError, match="missing or changed"):
        _copy_failure_screenshot({"evidence": {"failure_screenshot": ref}}, tmp_path, "fixture")


@pytest.mark.parametrize("legacy", [True, False])
def test_fixed_input_pages_scope_qualification_to_measured_identity(legacy) -> None:
    lang = "en"
    identity = _legacy_identity()
    if not legacy:
        identity["results_sha256"] = "f" * 64
    notice = _validity_notice_html(_validity_notice(identity), lang)
    task = {"task_id": 29, "task": {"intent": "Find a post"}, "tool_calls": []}
    attempt = {
        "engine": "moli",
        "participant_id": "moli",
        "task_id": 29,
        "status": "pass",
        "completed_action_count": 0,
        "action_count": 0,
        "duration_ms": 0,
        "planned_actions": [],
    }
    evidence = {
        "programmatic_failure": {"stage": "pass", "step": None, "message": ""},
        "review": None,
        "trajectory": [],
        "screenshot": None,
    }
    pages = [
        _task_page(lang, task, [], notice),
        _detail_page(lang, attempt, task, {"label": "Moli"}, evidence, [], notice),
    ]
    for html in pages:
        assert ('class="callout historical-validity"' in html) is legacy
        assert ("legacy protocol" in html) is legacy


def test_site_reset_and_readiness_are_available_in_public_result_evidence(
    tmp_path: Path,
) -> None:
    refs = {}
    for name, value in (
        ("site_reset", {"task_id": 29, "sites": {"reddit": {"old_pod": "old", "new_pod": "new"}}}),
        ("readiness", {"site": "reddit", "stable_http_status": 200}),
    ):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        refs[name] = {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    attempt = {
        "engine": "chromium",
        "participant_id": "chromium",
        "task_id": 29,
        "status": "pass",
        "process_status": "pass",
        "evaluator_status": "pass",
        "action_count": 1,
        "completed_action_count": 1,
        "duration_ms": 100,
        "evidence": refs,
    }
    public = _public_evidence(attempt, None, tmp_path / "report")
    assert public["site_reset"]["sites"]["reddit"] == {
        "old_pod": "old",
        "new_pod": "new",
    }
    assert public["readiness"]["stable_http_status"] == 200
    stored = json.loads(
        (tmp_path / "report/data/evidence/chromium-29.json").read_text(encoding="utf-8")
    )
    assert stored["site_reset"] == public["site_reset"]


def test_missing_submission_is_located_at_trigger_without_calling_it_a_failed_action(
    tmp_path: Path,
) -> None:
    trace = [
        {"index": 1, "arguments": {"action": "navigate"}, "status": "success", "result": "Opened"},
        {
            "index": 2,
            "arguments": {"action": "evaluate"},
            "status": "success",
            "result": "Save scheduled",
        },
        {
            "index": 3,
            "arguments": {"action": "wait"},
            "status": "success",
            "result": "Wait completed",
        },
    ]
    evaluation = {
        "status": "failure",
        "evaluators_results": [
            {
                "evaluator_name": "NetworkEventEvaluator",
                "expected": {"http_method": "POST", "url": "/product/save"},
                "assertions": [
                    {
                        "assertion_name": "missing_navigation_event",
                        "assertion_msgs": ["Required POST was not observed"],
                    }
                ],
            }
        ],
    }
    refs = {}
    for name, value in (("trace", trace), ("evaluation", evaluation)):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        refs[name] = {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    attempt = {
        "engine": "moli",
        "participant_id": "moli",
        "task_id": 464,
        "status": "fail",
        "process_status": "pass",
        "evaluator_status": "fail",
        "action_count": 3,
        "completed_action_count": 3,
        "duration_ms": 1000,
        "evidence": refs,
    }
    public = _public_evidence(attempt, None, tmp_path / "report")
    finding = public["programmatic_failure"]
    assert finding["stage"] == "side_effect_not_observed"
    assert finding["step"] is None
    assert finding["trigger_step"] == 2
    assert finding["message"].endswith("Required POST was not observed")
    assert finding["expected_network"][0]["http_method"] == "POST"
    attempt["planned_actions"] = [step["arguments"] for step in trace]
    task = {"task_id": 464, "task": {"intent": "Save product", "sites": ["shopping_admin"]},
            "tool_calls": attempt["planned_actions"]}
    zh = _detail_page("zh", attempt, task, {"label": "Moli"}, public, [])
    en = _detail_page("en", attempt, task, {"label": "Moli"}, public, [])
    assert "网络验收条件未满足" in zh
    assert "Network acceptance not satisfied" in en


def test_supplemental_requests_keep_unavailable_url_and_observed_version():
    from harness.trajectory_replay.webarena_report import _supplemental_diagnostic_html
    diagnostic = {'observations': [{'method': 'release', 'version': 'OtherBrowser 9',
        'observations': [{'delay': 0, 'state': {'httpReads': [
            {'status': 503, 'error': 'Read failed before a URL was recorded'},
            {'url': '/observed-endpoint', 'status': 200}]}}]}]}
    html = _supplemental_diagnostic_html(diagnostic, 'en')
    assert 'OtherBrowser 9' in html and 'Moli 1.1.8' not in html
    assert 'Not recorded' in html and '/observed-endpoint' in html
    assert 'Read failed before a URL was recorded' in html


def test_environment_page_never_names_a_recording_gateway(tmp_path: Path, monkeypatch) -> None:
    _, _, _, profile, _, _, files = build_replay_fixture(tmp_path, monkeypatch)
    gateway = ".".join(("10", "77", "3", "9"))
    monkeypatch.setenv("WEBARENA_RECORDING_GATEWAYS", gateway)

    def environment_page(hosts: list[str], name: str, language: str) -> str:
        execution = {
            key: value for key, value in profile["execution"].items() if key != "site_stack"
        }
        files["profile.json"].write_text(
            json.dumps({**profile, "execution": {**execution, "trusted_source_site_hosts": hosts}}),
            encoding="utf-8",
        )
        output = tmp_path / name
        build_webarena_replay_report(
            results_path=files["results.json"], dataset_path=files["dataset.json"],
            review_path=files["review.json"], profile_path=files["profile.json"],
            output_dir=output, language=language,
        )
        route = "en/environment.html" if language == "en" else "environment.html"
        return (output / route).read_text(encoding="utf-8")

    page = environment_page([gateway, "host.docker.internal"], "english", "en")
    assert gateway not in page
    assert "Colima" in page


def test_only_failed_inventory_rows_offer_a_diagnosis(tmp_path, monkeypatch):
    output, *_ = build_replay_fixture(tmp_path, monkeypatch, failed=True)
    page = BeautifulSoup((output / "results.html").read_text(encoding="utf-8"), "html.parser")
    rows = page.select(".inventory tbody tr")
    assert any(row["data-status"] != "pass" for row in rows)
    for row in rows:
        assert bool(row.select("[data-open-diagnosis]")) == (row["data-status"] != "pass")


@pytest.mark.parametrize("kind,category,label", [
    ("authoritative_successful_browser_use_execution", "autonomous", "Autonomous success"),
    ("expert_repair_spec", "repaired", "Repaired and checked"),
    ("first_pass_portable_suite", "recorded", "Recorded trajectory"),
    ("future_recorded_source", "recorded", "Recorded trajectory"),
])
def test_report_sources_cover_catalog_and_future_recordings(
    tmp_path, monkeypatch, kind, category, label,
):
    output, manifest, *_ = build_replay_fixture(tmp_path, monkeypatch, source_kind=kind)
    assert manifest["trajectory_source_counts"] == {category: 1}
    page = BeautifulSoup((output / "en/dataset.html").read_text(encoding="utf-8"), "html.parser")
    summary = page.select_one("[data-source-category]")
    assert summary["data-source-category"] == category
    assert summary["data-source-count"] == "1" and label in summary.get_text()
    assert page.select_one("[data-dataset-table] tbody tr")["data-source"] == category
    detail = BeautifulSoup((output / "en/task/29.html").read_text(encoding="utf-8"), "html.parser")
    assert label in detail.get_text()


@pytest.mark.parametrize("changed", ["summary", "row", "filter"])
def test_source_release_gate_rejects_misleading_inventory(tmp_path, monkeypatch, changed):
    from harness.trajectory_replay.webarena_report_check import _check_trajectory_sources
    output, manifest, *_ = build_replay_fixture(
        tmp_path, monkeypatch, source_kind="first_pass_portable_suite",
    )
    _check_trajectory_sources(output, manifest)
    file = output / "dataset.html"
    source = file.read_text(encoding="utf-8")
    old, new = {
        "summary": ('data-source-count="1"', 'data-source-count="0"'),
        "row": ('data-source="recorded"', 'data-source="repaired"'),
        "filter": ('<option value="recorded">', '<option value="repaired">'),
    }[changed]
    assert old in source
    file.write_text(source.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match="trajectory source"):
        _check_trajectory_sources(output, manifest)


@pytest.mark.parametrize("failed", [False, True])
def test_retry_keeps_one_terminal_result_and_charges_both_calls(tmp_path, monkeypatch, failed):
    output, _, _, profile, data, attempts, files = build_replay_fixture(
        tmp_path, monkeypatch, failed=failed)
    profile["methods"][1]["retry_failed_task"] = True
    files["profile.json"].write_text(json.dumps(profile), encoding="utf-8")
    first = dict(attempts[1], status="fail", duration_ms=320, error="Initial failure")
    data["physical_executions"] = [first, *attempts]

    def render():
        build_webarena_replay_report(
            results_path=files["results.json"], dataset_path=files["dataset.json"],
            review_path=files["review.json"], profile_path=files["profile.json"],
            output_dir=output, language="en",
        )

    render()
    rows = json.loads((output / "data/results.json").read_text(encoding="utf-8"))
    current, = [row for row in rows if row["participant_id"] == "moli-old"]
    assert current["duration_ms"] == 420
    assert current["status"] == ("fail" if failed else "pass")
    assert rows[0]["duration_ms"] == 100
    assert "Initial failure" not in json.dumps(rows)
    assert attempts[1]["duration_ms"] == 100
    for invalid in ([dict(first, status="pass"), *attempts], [first, first, *attempts],
                    [dict(first, planned_actions_sha256="x"), *attempts]):
        data["physical_executions"] = invalid
        with pytest.raises(ValueError, match="retry"):
            render()
