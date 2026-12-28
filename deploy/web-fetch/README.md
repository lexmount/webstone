# Run the six Web Fetch methods on Linux

Build once from a Git commit. Give each job the same image, one provider and a
fresh output directory. The image contains the browser engines, Webstone,
the scorer and the public inputs. Jobs need outbound access to the test pages.
They need no provider credentials, Docker socket or shared browser service.

## Build and check the inputs

Use Bash, Git and Docker on a Linux x86-64 host. Run these commands from the
repository root at the commit under test. The build uses the committed tree
and ignores local edits, caches and environment files.

```sh
git rev-parse HEAD
deploy/web-fetch/run build
deploy/web-fetch/run plan
```

The build downloads the releases listed in
[the method definitions](../../src/harness/web_fetch/data/markdown-cli.json)
and the default Web Fetch suite from [the global lock](../../src/harness/benchmarks/data-lock.json).
It checks the archives and executables and installs the reference inputs.
`plan` runs offline. It checks the task inventory, frozen inputs, executable
pins and category settings without requesting any test pages.

| Provider | Engine | Input to the scorer |
| --- | --- | --- |
| `diting` | Diting 0.22.0 | Native CLI Markdown |
| `moli-webfetch` | Moli 1.1.37 | Native CLI Markdown |
| `lightpanda` | Lightpanda 1.0.11 | Native CLI Markdown |
| `obscura` | Obscura 0.3.0 | Native CLI Markdown |
| `chromium` | Chrome Headless Shell 159.0.8154.112 | Rendered DOM via the shared converter |
| `kitesurf-local` | Kitesurf 2026.12.7 | Local CDP DOM via the shared converter |

Both HTML routes use [the same node-html-markdown 2.0.0 settings](../../src/harness/web_fetch/data/html-markdown.json).
The common 45-second deadline includes conversion. The runner makes one
attempt per task, with one worker, a one-second delay and no retries.
Main and Full score the same response. The three original-file tasks remain
in the denominator as unsupported by these Markdown routes.

## Submit a job

```sh
batch=$(mktemp -d)
deploy/web-fetch/run smoke diting "$batch/check"
```

`smoke` requests one live example and marks the evidence as diagnostic.
For the complete suite, submit the following command once per provider
listed by `plan`. Use a separate batch directory for each experiment.

```sh
deploy/web-fetch/run full diting "$batch/diting"
```

Each job runs under a 2 CPU, 4 GiB limit with 512 MiB of shared memory.
Six simultaneous jobs require 12 CPUs and 24 GiB plus host overhead. Queue
excess jobs. Keep the host class, region, network policy and time window
consistent. Use native x86-64 for measurements. Emulation is useful for
checking the setup but changes timing and timeout behavior.

For a remote job service, push the built image to a registry you control,
select it by digest, and supply `full` and the provider name as separate
arguments. Mount a fresh writable volume at `/out`, set `WEBSTONE_IMAGE_ID`
to that digest and apply the same limits and isolation as [the launcher](run).
The default UID is 10001. The default command only prints the plan.
Kitesurf starts inside its job and binds to loopback. The Chromium job
uses `--no-sandbox` because the container blocks nested user namespaces.
Run each job on a disposable isolated worker with no secrets, no host network,
no elevated capabilities and no access to internal services. Restrict egress
to public destinations at the worker boundary.

## Accept a batch

Keep the entire directory from each successful job. `job.json` records the
source commit, image identity and dataset revision. `run/` contains the
manifest, task definitions, results, summary and response evidence.
A failed task counts toward the result. An interrupted job leaves its evidence
in place. Start a replacement in a new directory and keep the original for review.

Before requesting review, check that all six jobs used one commit, one image
and one dataset hash. This lock selects 532 tasks per provider, so a complete
batch has 3,192 unique provider/task pairs. Attach the artifact location and
reviewed results to the PR. Keep raw evidence outside Git. Report generation,
publication and merge are separate decisions.

Preserve the built image by digest for exact runtime reuse. Rebuilding can
pick up newer OS packages. Live sites can change between runs.
