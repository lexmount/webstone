"""The dispatch workflow must keep methods isolated and evidence off public logs."""

import hashlib
import json
from pathlib import Path

import pytest
import yaml

from scripts.webfetch_ci import collect

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "src/harness/web_fetch/data"


def test_only_manual_jobs_seal_outputs_per_attempt():
    workflow = yaml.load((ROOT / ".github/workflows/webfetch.yml").read_text(encoding="utf-8"),
                         Loader=yaml.BaseLoader)
    assert set(workflow["on"]) == {"workflow_dispatch"}
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["measure"]
    assert job["runs-on"] == "ci-docker-${{ github.run_id }}-${{ github.run_attempt }}"
    assert job["strategy"]["fail-fast"] == "false"
    assert sorted(job["strategy"]["matrix"]["engine"]) == [
        "chromium", "diting", "kitesurf-local", "lightpanda", "moli-webfetch", "obscura",
    ]
    upload, = [step["with"] for step in job["steps"]
               if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert upload["path"] == "${{ runner.temp }}/evidence.cms"
    assert "${{ github.run_attempt }}" in upload["name"]
    assert "${{ matrix.engine }}" in upload["name"]


def test_bound_sample_before_offline_collection(tmp_path, monkeypatch):
    for key in ("GITHUB_SHA", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "BUNDLE"):
        monkeypatch.setenv(key, "local")
    dataset = (DATA / "fixture-dataset.json").read_bytes()
    (tmp_path / "dataset.json").write_bytes(dataset)
    plans = tmp_path / "plans"
    plans.mkdir()
    sample = {"completed_calls": 1, "wall_seconds": 1, "max_in_flight": 1}
    raw = json.dumps(sample).encode()
    plan = {
        "planned_calls": len(json.loads(dataset)["cases"]),
        "wall_time_budget_seconds": 60,
        "execution_policy": {
            "purpose": "quality", "max_in_flight": 1, "serial_reason": "One browser",
            "resources": {"browser": {"capacity": 1, "reason": "One session"}},
        },
        "preflight": dict(sample, evidence_path="sample.json",
                          evidence_sha256=hashlib.sha256(raw).hexdigest()),
    }
    (plans / "fixture.json").write_text(json.dumps(plan), encoding="utf-8")
    output = tmp_path / "result"
    config = DATA / "fixture-providers.json"
    (plans / "sample.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="Preflight evidence changed"):
        collect(tmp_path, output, config, "fixture")
    assert not output.exists()
    (plans / "sample.json").write_bytes(raw)
    collect(tmp_path, output, config, "fixture")
    records = (output / "evidence/calls/results.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["case_id"] for line in records] == [
        case["id"] for case in json.loads(dataset)["cases"]
    ]
    assert json.loads((output / "receipt.json").read_bytes())["dataset_sha256"] == hashlib.sha256(
        dataset
    ).hexdigest()
