"""Rotate methods on one measurement host. A failed block cannot be resumed selectively."""

import platform
import subprocess
import tempfile
from pathlib import Path

from harness.adapters import Registry
from harness.benchmark_execution import ExecutionPolicy, Job, exclusive_policy, run_jobs
from harness.browser_engine import blood, native
from harness.browser_engine.methods import METHODS
from harness.record_io import file_sha256, read_json, same_json_record, write_json
from harness.safety import reject_evidence_symlinks

BENCHMARKS = Registry("engine benchmark")
BENCHMARKS.register(blood.ID, blood)
POLICY = exclusive_policy(
    "host",
    "Overlapping browsers contaminate isolated latency and working set measurements",
    purpose="latency",
)


def plan(adapter, methods, smoke=False):
    for task, n in adapter.TASKS.items():
        for r in range(-1 if task in adapter.WARMUPS else 0, 1 if smoke else n):
            offset = r % len(methods)
            for method in methods[offset:] + methods[:offset]:
                key = f"{task}-{r}-{method}"
                yield Job(key, ("host",), (method, task, r, key))


def run(benchmark, methods, cache, output, preflight):
    adapter = BENCHMARKS.get(benchmark)
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise ValueError("Use Apple Silicon macOS for native acquisition")
    if len(set(methods)) != len(methods) or not methods or adapter.CONTROL not in methods:
        raise ValueError("Select distinct browsers including the Chromium screenshot control")
    specs = {m: METHODS[m] for m in methods}
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        flags = adapter.prepare(root, cache.resolve(), specs)
        metadata = dict(
            benchmark=benchmark,
            methods=methods,
            policy=POLICY,
            preflight=preflight,
            host=platform.platform(),
            cpu=subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"], text=True
            ).strip(),
            node=subprocess.check_output(["node", "--version"], text=True).strip(),
            go=subprocess.check_output(["go", "version"], text=True).strip(),
            binaries={},
            sources=adapter.SOURCES,
            flags=flags,
        )
        for method, spec in specs.items():
            path = root / method / spec.binary
            if file_sha256(path) != spec.digest or spec.version not in subprocess.check_output(
                [path, "--version"], text=True
            ):
                raise ValueError("Browser version mismatch")
            metadata["binaries"][method] = spec.implementation_identity()
        write_json(output / "plan.json", metadata)
        with adapter.environment(root):
            for smoke in [True] if preflight else [True, False]:
                dest = output / ("preflight" if smoke else "trials")
                dest.mkdir()

                def execute(payload, dest=dest, smoke=smoke):
                    method, task, r, key = payload
                    artifact = dest / (key + adapter.extension(task))
                    values = adapter.trial(
                        root, flags, method, specs[method], task, artifact, smoke
                    )
                    adapter.check_trial(task, values, artifact, smoke)
                    return dict(
                        method=method,
                        task=task,
                        round=r,
                        values=values,
                        sha256=file_sha256(artifact),
                    )

                def commit(job, value, error, dest=dest):
                    print(job.key, value and value["values"], flush=True)
                    write_json(
                        dest / (job.key + ".json"),
                        value if not error else {"failure": type(error).__name__},
                    )
                    if error:
                        raise error

                run_jobs(
                    plan(adapter, methods, smoke),
                    execute,
                    commit,
                    ExecutionPolicy.from_dict(POLICY),
                )
                for task in adapter.STABLE_IMAGES:
                    for image in dest.glob(f"{task}-*.png"):
                        native.verify_png(image, dest / f"{task}-0-{adapter.CONTROL}.png")
        write_json(
            output / "inventory.json",
            {str(f.relative_to(output)): file_sha256(f) for f in output.rglob("*") if f.is_file()},
        )


def validate_plan(meta):
    import json

    adapter = BENCHMARKS.get(meta["benchmark"])
    methods = meta["methods"]
    if (
        meta["preflight"]
        or meta["sources"] != json.loads(json.dumps(adapter.SOURCES))
        or meta["policy"] != POLICY
    ):
        raise ValueError("Require a full run with matching sources and policy")
    if (
        not methods
        or len(methods) != len(set(methods))
        or set(methods) != set(meta["binaries"])
        or adapter.CONTROL not in methods
    ):
        raise ValueError("Invalid browser matrix")
    if meta.get("synthetic"):
        if methods != ["chromium", "sample"]:
            raise ValueError("Unknown example")
    else:
        if set(meta) != {
            "benchmark",
            "methods",
            "policy",
            "preflight",
            "host",
            "cpu",
            "node",
            "go",
            "binaries",
            "sources",
            "flags",
        }:
            raise ValueError("Unexpected run metadata")
        for key in methods:
            if (
                key not in METHODS
                or meta["binaries"][key] != METHODS[key].implementation_identity()
            ):
                raise ValueError("Method identity mismatch")
    return adapter


def validate_values(adapter, task, values):
    from math import isfinite

    if (
        not isinstance(values, dict)
        or set(values) != adapter.FIELDS[task]
        or any(type(v) not in (int, float) or not isfinite(v) or v <= 0 for v in values.values())
    ):
        raise ValueError("Invalid measurement: " + task)


def aggregate(adapter, methods, rows):
    from statistics import median

    scores = {}
    for method in methods:
        scores[method] = {}
        for metric, (_, _, count) in adapter.METRICS.items():
            values = [
                row["values"][metric]
                for row in rows
                if row["method"] == method and metric in row["values"]
            ]
            if len(values) != count:
                raise ValueError("Unexpected observation count")
            scores[method][metric] = median(values)
    return scores


def collect(run):
    reject_evidence_symlinks(run)
    inventory = read_json(run / "inventory.json")
    actual = {
        str(f.relative_to(run)): file_sha256(f)
        for f in run.rglob("*")
        if f.is_file() and f.parent != run
    }
    actual["plan.json"] = file_sha256(run / "plan.json")
    if actual != inventory or any(
        p.name not in {"inventory.json", "plan.json", "scored.json"}
        for p in run.iterdir()
        if p.is_file()
    ):
        raise ValueError("Evidence hash mismatch")
    meta = read_json(run / "plan.json")
    adapter = validate_plan(meta)
    methods = meta["methods"]
    rows = []
    required = {"plan.json"}
    for smoke in [True, False]:
        directory = run / ("preflight" if smoke else "trials")
        population = None
        images = {}
        for job in plan(adapter, methods, smoke):
            method, task, r, key = job.payload
            receipt = directory / (key + ".json")
            artifact = directory / (key + adapter.extension(task))
            required.update(str(p.relative_to(run)) for p in (receipt, artifact))
            row = read_json(receipt)
            if (
                set(row) != {"method", "task", "round", "sha256", "values"}
                or (row["method"], row["task"], row["round"]) != (method, task, r)
                or row["sha256"] != file_sha256(artifact)
            ):
                raise ValueError("Invalid attempt: " + key)
            values = row["values"]
            validate_values(adapter, task, values)
            urls = adapter.check_trial(task, values, artifact, smoke)
            if urls and not smoke:
                if population is not None and urls != population:
                    raise ValueError("Different URL sets")
                population = urls
            if task in adapter.STABLE_IMAGES:
                native.verify_png(artifact, directory / f"{task}-0-{adapter.CONTROL}.png")
                if r >= 0 and images.setdefault(method, row["sha256"]) != row["sha256"]:
                    raise ValueError("Unstable PNG")
            if not smoke and r >= 0:
                rows.append(row)
    if required != set(inventory):
        raise ValueError("Unexpected evidence")
    scores = aggregate(adapter, methods, rows)
    return dict(plan=meta, rows=rows, scores=scores, inventory=file_sha256(run / "inventory.json"))


def score(run):
    data = collect(run)
    with (run / "scored.json").open("xb") as stream:
        from harness.record_io import json_bytes

        stream.write(json_bytes(data))
    return data


def saved(run):
    reject_evidence_symlinks(run)
    model = read_json(run / "scored.json")
    if not same_json_record(model, collect(run)):
        raise ValueError("Saved results differ from evidence")
    return model
