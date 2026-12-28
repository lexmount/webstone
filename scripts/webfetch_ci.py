"""Collect one Web Fetch method with the shared preflight and workflow owners."""

import json
import os
import platform
import sys
from pathlib import Path

from harness.benchmark_execution import assess_execution
from harness.record_io import file_sha256
from harness.workflow import execute


def collect(inputs: Path, output: Path, provider_config: Path, engine: str) -> None:
    dataset = inputs / "dataset.json"
    plan_path = inputs / "plans" / f"{engine}.json"
    plan = json.loads(plan_path.read_bytes())
    assessment = assess_execution(plan, evidence_root=plan_path.parent)
    ids = [case["id"] for case in json.loads(dataset.read_bytes())["cases"]]
    if not engine or "," in engine or engine not in json.loads(provider_config.read_bytes())["providers"]:
        raise ValueError("Select one configured method")
    if assessment["max_in_flight"] != 1 or assessment["planned_calls"] != len(ids):
        raise ValueError("Expected one worker and one call per case")
    if assessment["wall_time_budget_seconds"] > 5400:
        raise ValueError("The plan exceeds the collection deadline")
    args = [
        "--certified", "--dataset", str(dataset.resolve()), "--case-ids", ",".join(ids),
        "--provider-config", str(provider_config.resolve()), "--providers", engine,
        "--workers", "1", "--timeout", "45", "--max-failure-retries", "0",
        "--work-root", "{run}/work", "--output", "{run}/calls",
    ]
    observer = inputs / "observer" / "browser"
    if observer.is_file():
        args.extend(["--browser-binary", str(observer.resolve())])
    profile = {
        "schema": "webstone_workflow/1", "track": "webfetch",
        "stages": [{
            "id": "collect", "command": "run", "args": args, "inputs": [],
            "outputs": ["calls"], "timeout_seconds": assessment["wall_time_budget_seconds"],
        }],
    }
    output.mkdir()
    receipt = {
        "engine": engine, "commit": os.environ["GITHUB_SHA"], "bundle": os.environ["BUNDLE"],
        "run": os.environ["GITHUB_RUN_ID"], "attempt": os.environ["GITHUB_RUN_ATTEMPT"],
        "platform": platform.platform(), "dataset_sha256": file_sha256(dataset),
        "providers_sha256": file_sha256(provider_config), "plan": plan, "assessment": assessment,
    }
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    path = output / "profile.json"
    path.write_text(json.dumps(profile), encoding="utf-8")
    execute(path, output / "evidence")


if __name__ == "__main__":
    collect(Path(sys.argv[1]), Path(sys.argv[2]), Path("configs/providers.webfetch-local.json"),
            os.environ["ENGINE"])
