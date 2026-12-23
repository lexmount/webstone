"""Certified entry points honor caller paths and reject drift before issuing a receipt."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from harness.record_io import file_sha256
from harness.web_fetch import webmainbench_certification as certification
from harness.web_fetch.frozen_inputs import input_contract
from harness.web_fetch.webmainbench_scoring import CORE_METRICS, aggregate
from tests.webmainbench_case_fixture import certification_fixture, measured_shard, write_rows
from tests.helpers import write_json


CASES = 5


@pytest.fixture
def command_inputs(tmp_path, monkeypatch):
    """The shared fixture shrunk to five cases; the 545 count is a dataset constant."""
    monkeypatch.chdir(tmp_path)
    root, profile, records = certification_fixture(tmp_path)
    records = records[:CASES]
    write_rows(root / "source.jsonl", records)
    ids = "".join(row["track_id"] + "\n" for row in records).encode()
    profile.update(
        case_count=CASES,
        source_dataset_sha256=file_sha256(root / "source.jsonl"),
        case_ids_sha256=hashlib.sha256(ids).hexdigest(),
    )
    for path in ("profile.json", "evaluation/webmainbench-full/current-report.json"):
        write_json(root / path, profile)
    return root, profile, records


def arguments():
    return ["--source", "source.jsonl", "--scorer", "scorer", "--profile", "profile.json",
            "--output-root", "run", "--config", "providers.json", "--env-file", "credentials.env"]


def install_child(command_inputs, monkeypatch, *, after=None):
    root, profile, records = command_inputs
    original = subprocess.run
    commands = []

    def child(command, **kwargs):
        if "--providers" not in command:
            return original(command, **kwargs)
        commands.append(command)
        assert command[1:6] == ["-m", "harness.web_fetch", "run", "--benchmark", "webmainbench"]
        for option in ("--dataset", "--output", "--provider-config", "--env-file"):
            if option != "--env-file" or option in command:
                assert Path(command[command.index(option) + 1]).is_absolute()
        assert kwargs.get("cwd", root) == root
        provider = command[command.index("--providers") + 1]
        measured_shard(Path(command[command.index("--output") + 1]), provider, records, profile)
        if after:
            after(root, provider)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", child)
    return commands


def test_declared_method_subset_and_caller_relative_paths(command_inputs, monkeypatch):
    root, profile, _ = command_inputs
    commands = install_child(command_inputs, monkeypatch)
    certification.main(arguments())
    receipt = json.loads((root / "run/cohort-certificate.json").read_text(encoding="utf-8"))
    assert [row["provider"] for row in receipt["providers"]] == profile["providers"]
    assert all("--preserve-original-origin" not in cmd for cmd in commands)
    assert len(commands) == 2
    assert receipt["preflight"] == receipt["postflight"]


@pytest.mark.parametrize("served_at_origin", [True, False])
def test_certified_original_origin_requires_matching_evidence(command_inputs, monkeypatch, served_at_origin):
    root, profile, _ = command_inputs
    write_json(root / "profile.json", {**profile, "preserve_original_origin": True})

    def record_contract(root, provider):
        path = root / "run" / provider / "dataset.json"
        dataset = json.loads(path.read_text(encoding="utf-8"))
        write_json(path, {**dataset, "input_contract": input_contract(served_at_origin)})

    commands = install_child(command_inputs, monkeypatch, after=record_contract)
    if served_at_origin:
        certification.main(arguments())
        assert commands and all("--preserve-original-origin" in cmd for cmd in commands)
    else:
        with pytest.raises(ValueError, match="origin"):
            certification.main(arguments())
        assert not (root / "run/cohort-certificate.json").exists()


def test_explicit_profile_and_default_config_belong_to_caller_directory(command_inputs, monkeypatch):
    commands = install_child(command_inputs, monkeypatch)
    certification.main(["--source", "source.jsonl", "--scorer", "scorer", "--profile", "profile.json", "--output-root", "run"])
    assert len(commands) == 2
    assert (command_inputs[0] / "run/cohort-certificate.json").is_file()


def test_invalid_profile_stops_before_any_child(command_inputs, monkeypatch):
    root, original, _ = command_inputs
    commands = install_child(command_inputs, monkeypatch)
    providers = original["providers"]
    for damage in (
        {"providers": []},
        {"providers": [*providers, providers[0]]},
        {"providers": [*providers, "unregistered"]},
        {"versions": {name: value for name, value in original["versions"].items() if name != "obscura"}},
        {"preserve_original_origin": "false"},
        {"timeout_seconds": 0},
        {"max_failure_retries": -1},
    ):
        write_json(root / "profile.json", {**original, **damage})
        with pytest.raises((SystemExit, ValueError)):
            certification.main(arguments())
            pytest.fail(str(damage))
        assert commands == []
        assert not (root / "run").exists()


def test_dirty_scorer_is_rejected_before_calls(command_inputs, monkeypatch):
    root, *_ = command_inputs
    (root / "scorer/webmainbench/metrics/metric.py").write_text("different scorer", encoding="utf-8")
    commands = install_child(command_inputs, monkeypatch)
    with pytest.raises(ValueError, match="clean"):
        certification.main(arguments())
    assert commands == []
    assert not (root / "run").exists()


@pytest.mark.parametrize("changed", ["profile", "config", "source"])
def test_input_drift_never_produces_a_certificate(command_inputs, monkeypatch, changed):
    def after(root, _provider):
        path = root / {"profile": "profile.json", "config": "providers.json", "source": "source.jsonl"}[changed]
        path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")

    commands = install_child(command_inputs, monkeypatch, after=after)
    with pytest.raises(ValueError, match="changed"):
        certification.main(arguments())
    assert len(commands) == 1
    assert not (command_inputs[0] / "run/cohort-certificate.json").exists()


def test_earlier_method_drift_is_rejected_before_certification(command_inputs, monkeypatch):
    def after(root, provider):
        if provider == "obscura":
            (root / "run/chromium/artifacts/case-0.md").write_text("changed earlier method", encoding="utf-8")

    commands = install_child(command_inputs, monkeypatch, after=after)
    with pytest.raises(ValueError, match="artifact mismatch"):
        certification.main(arguments())
    assert len(commands) == 2
    assert not (command_inputs[0] / "run/cohort-certificate.json").exists()


def install_scoring_child(command_inputs, monkeypatch, *, after=None):
    install_child(command_inputs, monkeypatch)
    certification.main(arguments())
    original = subprocess.run
    commands = []
    root, profile, _ = command_inputs

    def score(command, **kwargs):
        if "--evidence" not in command:
            return original(command, **kwargs)
        commands.append(command)
        assert command[1:3] == ["-m", "harness.web_fetch.webmainbench_scoring"]
        assert kwargs.get("cwd", root) == root
        for option in ("--evidence", "--dataset", "--scorer-repo"):
            assert Path(command[command.index(option) + 1]).is_absolute()
        shard = Path(command[command.index("--evidence") + 1])
        rows = certification.read_jsonl(shard / "results.jsonl")
        scored = [{**row, "metrics": {name: {"score": 0.5, "success": True} for name in CORE_METRICS}} for row in rows]
        write_rows(shard / "scored-results.jsonl", scored)
        write_json(shard / "score-summary.json", {
            "provider": shard.name, "case_count": len(rows), "official_aggregate": aggregate(scored),
            "scorer": {"commit": profile["official_scorer_commit"], "metric_config": profile["metric_config"],
                       "metric_source_sha256": certification.scorer_source_binding(root / "scorer")}})
        if after:
            after(root, shard.name)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", score)
    return commands


def score_arguments():
    return ["--cohort", "run", "--source", "source.jsonl", "--scorer", "scorer", "--profile", "profile.json"]


def test_scoring_honors_paths_and_preserves_measurement_certificate(command_inputs, monkeypatch):
    commands = install_scoring_child(command_inputs, monkeypatch)
    root = command_inputs[0]
    before = (root / "run/cohort-certificate.json").read_bytes()
    certification.main_score(score_arguments())
    receipt = json.loads((root / "run/scoring-certificate.json").read_text(encoding="utf-8"))
    assert len(commands) == 2
    assert (root / "run/cohort-certificate.json").read_bytes() == before
    assert [r["provider"] for r in receipt["providers"]] == command_inputs[1]["providers"]


@pytest.mark.parametrize("damage", ["output", "cohort", "methods", "profile", "metadata-link", "log-link"])
def test_invalid_certified_inputs_stop_before_scoring(command_inputs, monkeypatch, damage):
    commands = install_scoring_child(command_inputs, monkeypatch)
    root = command_inputs[0]
    if damage == "output":
        (root / "run/chromium/artifacts/case-0.md").write_text("changed output", encoding="utf-8")
    elif damage in ("cohort", "methods"):
        path = root / "run/cohort-certificate.json"
        value = json.loads(path.read_text(encoding="utf-8"))
        if damage == "cohort":
            value["preflight"]["case_count"] = 1
        else:
            value["providers"].pop()
        write_json(path, value)
    elif damage == "profile":
        path = root / "profile.json"
        path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    else:
        target = root / "external.json"
        target.write_bytes((root / "run/chromium/dataset.json").read_bytes())
        path = root / "run/chromium" / ("dataset.json" if damage == "metadata-link" else "scoring.log")
        path.unlink(missing_ok=True)
        path.symlink_to(target)
    with pytest.raises((SystemExit, ValueError)):
        certification.main_score(score_arguments())
    assert commands == []
    assert not (root / "run/scoring-certificate.json").exists()


@pytest.mark.parametrize("changed", ["profile", "cohort", "earlier-method"])
def test_drift_during_scoring_never_receives_a_certificate(command_inputs, monkeypatch, changed):
    def after(root, _provider):
        path = root / {"profile": "profile.json", "cohort": "run/cohort-certificate.json",
                       "earlier-method": "run/chromium/results.jsonl"}[changed]
        path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")

    commands = install_scoring_child(command_inputs, monkeypatch, after=after)
    with pytest.raises(ValueError, match="changed|differs"):
        certification.main_score(score_arguments())
    assert len(commands) == 1
    assert not (command_inputs[0] / "run/scoring-certificate.json").exists()
