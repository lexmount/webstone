"""Run one local Web Fetch provider in a fresh, disposable job."""

import argparse
import json
import os
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from harness.benchmarks.data import binding
from harness.web_fetch.anomaly_review import detect_anomalies
from harness.web_fetch.config import load_dataset, load_provider_config, select_diagnostic_scope
from harness.web_fetch.markdown_delivery import CALL_SECONDS, validate_requests
from harness.web_fetch.providers import build_provider
from harness.web_fetch.reference_lifecycle import preflight_reference_checks
from harness.web_fetch.runner import run_evaluation
from lexbench_webfetch.metrics import summarize

DATASET = Path("/inputs/dataset.json")
CONFIG = Path("configs/providers.webfetch-local.json")
OUTPUT = Path("/out")
SMOKE = "webfetch--static-simple"


@contextmanager
def local_service(provider):
    if provider != "kitesurf-local":
        yield
        return
    with subprocess.Popen(["/opt/kitesurf/entrypoint.sh"]) as process:
        try:
            deadline = time.monotonic() + 30
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", 18787), timeout=1):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Local Kitesurf failed to start")
            yield
            if process.poll() is not None:
                raise RuntimeError("Local Kitesurf stopped during collection")
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


def review(rows, ids, provider):
    """Recover an inconsistent aggregate only when the saved results are complete."""
    run = OUTPUT / "run"
    saved = [json.loads(line) for line in (run / "results.jsonl").read_bytes().splitlines()]
    if (
        len(saved) != len(ids)
        or {row["case_id"] for row in saved} != ids
        or any(row["provider"] != provider for row in saved)
        or saved != rows
    ):
        raise ValueError("Result matrix differs from the submitted job")
    expected = summarize(saved)
    summary = run / "summary.json"
    corrections = []
    try:
        current = json.loads(summary.read_bytes())
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        current = None
    if current != expected:
        if summary.exists():
            summary.rename(run / "summary.original.json")
        summary.write_text(
            json.dumps(expected, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        corrections.append("rebuilt_summary")
    stats = {
        scope: expected["content_scopes"][scope]["providers"][provider]
        for scope in ("main", "full")
    }
    anomalies = detect_anomalies(run, saved, json.loads((run / "dataset.json").read_bytes()))
    review_record = {
        "anomalies": anomalies,
        "metrics": {scope: data["task_pass_rate"] for scope, data in stats.items()},
        "failed_requests": sum(not row["ok"] for row in saved),
        "unmeasured": {scope: data["task_unmeasured_attempts"] for scope, data in stats.items()},
        "corrections": corrections,
        "checked_tasks": len(saved),
    }
    (OUTPUT / "review.json").write_text(
        json.dumps(review_record, indent=2) + "\n", encoding="utf-8"
    )


def main():
    providers = load_provider_config(CONFIG)
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("plan", "smoke", "full"))
    parser.add_argument("provider", nargs="?", choices=providers)
    parser.add_argument("--delay", type=float, default=1.0, help="Seconds between calls")
    args = parser.parse_args()
    if (args.mode == "plan") != (args.provider is None):
        parser.error("Use plan alone, or specify one provider for smoke or full")

    track = binding("webfetch")
    release = track["datasets"][track["default_dataset"]]
    dataset, cases = load_dataset(DATASET, content_scope="main", scoring_scope="both")
    ids = {case.id for case in cases}
    if len(ids) != release["count"]:
        raise ValueError("Unexpected task inventory")
    receipt = {
        "commit": os.environ["WEBSTONE_COMMIT"],
        "image": os.getenv("WEBSTONE_IMAGE_ID"),
        "dataset": track["repository"],
        "revision": track["revision"],
        "suite": track["default_dataset"],
        "mode": args.mode,
        "tasks": 1 if args.mode == "smoke" else len(ids),
    }
    if args.mode == "plan":
        preflight_reference_checks(cases, DATASET)
        for name, config in providers.items():
            method = build_provider(name, config)
            validate_requests(method, cases, CALL_SECONDS, 1)
            if errors := method.validate():
                raise ValueError(f"{name}: {errors}")
        print(json.dumps({**receipt, "providers": list(providers)}, indent=2))
        return

    if any(OUTPUT.iterdir()):
        parser.error("Mount a new, empty output directory at /out")
    if args.mode == "smoke":
        dataset, cases = select_diagnostic_scope(dataset, cases, [args.provider], case_ids=SMOKE)
        ids = {SMOKE}
    else:
        dataset["coverage_plan"] = {case.track: [args.provider] for case in cases}
    method = build_provider(args.provider, providers[args.provider])
    with (OUTPUT / "job.json").open("x", encoding="utf-8") as stream:
        json.dump({**receipt, "provider": args.provider}, stream, indent=2)
    with local_service(args.provider):
        rows, _ = run_evaluation(
            output_dir=OUTPUT / "run",
            dataset_meta=dataset,
            dataset_path=DATASET,
            cases=cases,
            providers=[method],
            provider_config_path=CONFIG,
            runs=1,
            timeout=CALL_SECONDS,
            delay=args.delay,
            provider_concurrency=1,
        )
    review(rows, ids, args.provider)
    if args.mode == "smoke" and not rows[0]["ok"]:
        raise RuntimeError(f"Smoke request failed: {rows[0].get('error_type')}")


if __name__ == "__main__":
    main()
