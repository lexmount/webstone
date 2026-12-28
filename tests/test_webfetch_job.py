"""Exercise the container entry point offline with a complete two-task release."""

import json
import sys
from importlib import import_module

import pytest

from harness.web_fetch.benchmarks import LiveSuite
from tests.benchmarks.webfetch.test_content_scopes import annotated_case


@pytest.mark.parametrize("mode", ["smoke", "full"])
def test_job_keeps_failed_tasks_and_separates_diagnostics(tmp_path, monkeypatch, mode):
    job = import_module("deploy.web-fetch.job")
    dataset = tmp_path / "dataset.json"
    tasks = [
        dict(annotated_case(), id="webfetch--static-simple", name="Complete article body"),
        dict(annotated_case(), id="fixture-failure"),
    ]
    dataset.write_text(
        json.dumps({"id": "sample", "tool": "web_fetch", "cases": tasks}), encoding="utf-8"
    )
    track = {
        "repository": "example/fixture",
        "revision": "a" * 40,
        "default_dataset": "sample",
        "datasets": {"sample": {"count": 2}},
    }
    output = tmp_path / "out"
    output.mkdir()
    monkeypatch.setattr(job, "binding", lambda _: track)
    monkeypatch.setattr(job, "DATASET", dataset)
    monkeypatch.setattr(job, "OUTPUT", output)
    monkeypatch.setattr(job, "CONFIG", LiveSuite.default_provider_config)
    monkeypatch.setenv("WEBSTONE_COMMIT", "b" * 40)
    monkeypatch.setattr(sys, "argv", ["job", mode, "fixture", "--delay", "0.1"])
    job.main()

    run = output / "run"
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    rows = [
        json.loads(line)
        for line in (run / "results.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert manifest["parameters"]["delay"] == 0.1
    assert manifest["parameters"]["failure_retry_source"] == "runner_default"
    if mode == "full":
        assert len(rows[1]["provider_metadata"]["retry"]["attempts"]) == 2
    assert (manifest.get("evidence_state") == "diagnostic") == (mode == "smoke")
    assert [r["ok"] for r in rows] == ([True] if mode == "smoke" else [True, False])
    assert set(rows[0]["metrics"]["content_scope_metrics"]) == {"main", "full"}
    with pytest.raises(SystemExit):
        job.main()
