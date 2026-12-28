# Performance & Standards

Measure browser implementations on fixed workloads. Performance and standards
conformance answer different questions. Each benchmark declares its own metrics
and populations. The current benchmark measures performance only.

## Blood Bench

Blood Bench is the short display name for the Blood Browser benchmarks. The CLI and saved results retain their original IDs.

The [upstream protocol](https://github.com/context-dot-dev/blood-browser/blob/cef8ae911829962dbe3bb9b825526a9039ddd0e2/docs/BENCHMARKS.md)
uses two Lightpanda demo revisions. [Source pins](../../src/harness/browser_engine/blood.py)
select the clients, shop, 933-URL graph and screenshot page. The graph has
932 HTML files. Its directory and index URL both count. The private 240-page
recordings and Linux PSS results are outside this comparison.

From a clean checkout on Apple Silicon macOS, install uv, Node 24 with npm,
Go 1.27 and Xcode Command Line Tools. Use a quiet host with sandbox-exec,
curl and BSD tar. Keep ports 1234 and 19222 free. Public archives are verified
before extraction. The first build needs network access for Go and npm.
The [method registry](../../src/harness/browser_engine/methods.py) pins native
releases. No accounts or evaluation credentials are needed.

```sh
home="${WEBSTONE_DATA_HOME:-$HOME/.webstone}/browser-engine"
uv run --frozen --extra browser-engine webstone browser-engine run \
  --benchmark blood-browser-benchmarks --methods blood-browser moli chromium \
  --cache "$home/cache" --output "$home/run"
uv run --frozen webstone browser-engine score "$home/run"
uv run --frozen webstone browser-engine report "$home/run" --output "$home/report"
uv run --frozen webstone browser-engine check "$home/report"
uv run --frozen webstone browser-engine export "$home/run" --output "$home/submission.json"
```

Add `--preflight` with a separate output for a smoke test. Every full run
starts with two shop checks, ten URLs, screenshot controls and a size check per
method. The Chromium screenshot is the reference. The harness blocks external
image hosts through the Chromium resolver or a loopback sandbox. One browser
owns the host at a time. Order rotates each round. An interrupted or failed
block retains its files and cannot be scored or selectively retried. Use a new
run directory. Keep the cache. The export is local until supplied with a
publication receipt. See [submissions](../../CONTRIBUTING.md#add-a-method).

| Observation | Population and timer |
| --- | --- |
| Crawl | Three fresh browsers. Wall time covers the serial client command after CDP readiness. Each navigation waits for a link. The original 5 ms polling interval affects elapsed time. All URLs must be distinct and agree across methods. |
| CPU and RSS | Same crawls. Sample browser descendants roughly every 10 ms. Sum CPU deltas across cores and take the peak tree RSS. Short-lived processes can escape sampling. Shared mappings can count more than once. |
| Puppeteer | Three internal script timers, each covering 100 fresh contexts with price, image, related item and review assertions. |
| Cold screenshot | One warmup and 20 new processes per method. Stop at a complete 800 × 600 PNG before teardown. Check ink, at least 99% grayscale agreement with the control and stable image hashes. |
| Installed size | One uncompressed executable or distribution directory per method, in MiB. |

Use the median within each metric. A browser has 27 measured trials across
four workloads. CPU and RSS come from the same crawl. There is no combined score.

## Audit a report

Select a median to see its trials. Expand a record for the unrounded reading,
the receipt and output filenames, and the SHA-256 of the output. Each JSON
receipt uses zero-based rounds. The table starts at one. The archive includes
preflight checks and warmups, which do not contribute to the medians.

Download `evidence.zip` and `results.json` into an empty directory outside the
checkout. From the repository root, set `audit` to that directory and run:

```sh
unzip "$audit/evidence.zip" -d "$audit/run"
uv run --frozen --extra browser-engine webstone browser-engine score "$audit/run"
cmp "$audit/run/scored.json" "$audit/results.json"
```

The scorer verifies the file inventory, checks logs and images, and computes
medians from full-precision readings. The receipts retain the measured timings
and peak RSS. Logs and PNGs alone cannot reconstruct process counters or clocks.

## Offline example

On any host with uv, generate synthetic evidence, then exercise the same score,
report and release checks without downloading browsers. The example includes
the scoring stage. Its results cannot be submitted.

```sh
uv run --frozen python -m harness.browser_engine.example --output /tmp/browser-engine-example
uv run --frozen webstone browser-engine report /tmp/browser-engine-example --output /tmp/browser-engine-report
uv run --frozen webstone browser-engine check /tmp/browser-engine-report
```
