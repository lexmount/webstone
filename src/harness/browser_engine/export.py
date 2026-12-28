"""Project the saved scores into the website's submission contract."""

from harness.browser_engine.pipeline import BENCHMARKS, saved
from harness.results.export import submission


def export(run_dir, receipt=None):
    data = saved(run_dir)
    meta = data["plan"]
    if meta.get("synthetic"):
        raise ValueError("Synthetic measurements cannot be submitted")
    adapter = BENCHMARKS.get(meta["benchmark"])
    providers = []
    for key, scores in data["scores"].items():
        browser = meta["binaries"][key]
        providers.append(
            dict(
                id=key,
                name=browser["name"],
                description=f"{browser['name']} {browser['version']} · {meta['cpu']}",
                mode="local",
                scores=scores,
                passed=None,
            )
        )
    result = submission(
        benchmark=adapter.ID,
        definition=adapter.DEFINITION,
        task_count=sum(adapter.TASKS.values()),
        providers=providers,
        receipt=receipt,
        track="browser-engine",
        scope=adapter.SCOPE,
        metricSamples={
            k: dict(sampleCount=n, scope=f"{label} observations per browser.")
            for k, (label, _, n) in adapter.METRICS.items()
        },
    )
    result["source"].update(
        revision=adapter.REVISION, inputHashes={"inventory.json": data["inventory"]}
    )
    return result
