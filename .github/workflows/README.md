# GitHub workflows

`ci.yml` tests pull requests and release tags. Merging a PR does not repeat those checks on main. CI uses Python 3.11 and uv 0.7.8, with Node.js 22 for Node checks. Contributors use `make setup-test` and `make ci` locally.

`Select check scope` compares the complete PR merge tree with its base.
Documentation-only PRs use `make docs-check` in the static job; Python test,
installation and browser jobs are skipped. The [contributor guide](../../CONTRIBUTING.md#run-the-checks) lists the
eligible paths. Unknown paths or missing history require full checks, as do all
tags. Full checks run the static job, three Python shards,
installation and browser checks in parallel. Browser checks use Ubuntu 24.04, supported by the locked
Playwright; `ubuntu-latest` can advance to an unsupported browser platform:

| Job | Coverage |
| --- | --- |
| Static checks and Node suites | Naming, lint, shell scripts, the fixture smoke test, Node UI/native-adapter tests and the extraction SDK tests (`make ci-static`) |
| Python tests (1/3, 2/3, 3/3) | One Python shard each, and nothing else |
| Installation and packaging | Base installation and CLI language checks, sdist/pip installation, wheel smoke checks and all existing optional installation profiles |
| Rendered reference and report checks | Chromium reference capture, report interactions and Web Search visual checks |

Each Python test's node ID selects one of three shards through SHA-256, independent
of Python's random hash seed. Every shard uses the full inventory, so slow tests and
new directories can reach any runner. The three browser-test modules listed in
the Makefile run only in the dedicated browser job. Together these jobs cover the
complete Python suite without overlap. All must pass the existing required status.
Each Python shard runs four workers (`PYTEST_WORKERS=4`), with `--dist worksteal`
redistributing pending tests when a worker becomes available. Slow-test durations
appear in the job log. Locally, `make test-python` and `make ci` use one worker per
CPU (`PYTEST_WORKERS=auto`); `PYTEST_WORKERS=0` runs serially. `TEST_PATHS` selects
files or directories for focused local Python checks.

OCR loads `docs/references/review-guidelines.md`: the shared guide copied from `lexmount/ai-template-py`, with its source commit in the first line, followed by Webstone's supplement. To update the shared section, copy the new upstream text in an ordinary PR and update the commit.

The existing `Python 3.11` status requires successful scope selection and tests.
Full checks require the static job, every Python shard and successful installation and browser jobs; the
documentation path requires the static job to succeed and the Python, installation and browser jobs to be skipped. Failures, cancellations,
unexpected skips and unknown scopes fail the status. New commits cancel obsolete
CI runs for the same pull request. Tag runs each have a unique concurrency
group, so a newer run cannot replace an earlier pending run.

Job timeouts include setup: 20 minutes for tests, 15 for packaging, 10 for browser checks and 3 each for scope selection and the aggregate status. The browser test step retains its five-minute limit. Action references are pinned to full commits; Python, Node.js and uv versions are set through action inputs.

Code review is dispatched by the organization's [public OCR workflow](https://github.com/lexmount/github-policy-public/blob/main/.github/workflows/codex-code-review.yml). The dispatch job confirms durable task acceptance; the separate `ocr-review` status reports the backend's findings. The repository does not need a copied OCR workflow or local review credentials. Organization Rulesets manage review requirements separately from CI.

Project requirements remain in [AGENTS.md](../../AGENTS.md), with benchmark-specific requirements in [.agents/skills/benchmark-report](../../.agents/skills/benchmark-report/SKILL.md). Backend review-policy configuration is managed separately from the repository's workflows.

## PyPI publication

`publish-pypi.yml` runs when a `v*` software tag is pushed. Its build job waits for full CI on that tag and exact commit, including successful installation and packaging, before building distributions. The CI wait has a 25-minute limit within the build job's 30-minute budget. The build verifies the tag against project/lock metadata and checks the sdist and wheel metadata. It has read-only repository and Actions access; the isolated publishing job receives only an OIDC identity, downloads the built artifacts and uses the configured PyPI Trusted Publisher with attestations. PRs and ordinary main pushes cannot trigger publication.

Configure the `pypi` GitHub environment with maintainer approval and the matching PyPI publisher before a release. No PyPI password or long-lived token belongs in this repository. The [publication guide](../../docs/result-submissions.md#pypi-publication) lists the exact publisher fields. This workflow neither chooses a new version nor creates a tag; [software release authorization](../../docs/releases.md) remains separate.

## Benchmark comparison

Open **Actions → Benchmark comparison → Run workflow**. Leave the workflow
on the default branch. Enter the reviewed experiment branch in `source_branch`
and start with `smoke`. The experiment can be unmerged and does not need
its own workflow. To use a prebuilt image instead, leave the branch and
Dockerfile fields empty and supply `image` by digest.

```sh
gh workflow run webfetch.yml --ref main -f source_branch="$BRANCH" -f mode=smoke
gh workflow run webfetch.yml --ref main -f image="$IMAGE@sha256:$DIGEST" -f mode=smoke
```

### Build from a branch

Use a branch in this repository with reviewed, trusted writers. Check the
Dockerfile, dependencies and rights to distribute the image before dispatch.
The build fetches the branch tip once, logs its full commit and passes
`git archive` of that commit to Docker for Linux amd64. It sets the build
argument `WEBSTONE_COMMIT`. Provide a single `deploy/<track>/Dockerfile`,
or set `dockerfile` to one such path when several tracks are present.
See the [Web Fetch example](https://github.com/lexmount/webstone/pull/557).
The experiment supplies the image contents. The default branch owns the
host scripts, job definitions and evidence handling.

The build reuses the registry tag for the same commit and Dockerfile path.
Keep write access restricted to trusted publishers. The plan and every
measurement pull the same immutable digest. A new dispatch can pick up
a newer branch tip. Use the recorded image digest for an exact repeat
with a registry accessible to the runners. Keep the image until all
jobs and retries finish.

By default the build uses `ghcr.io/<owner>/<repository>-benchmark` and
the workflow token. Allow package creation and grant the repository
access if the package already exists. Only the build job requests package
write access. Check package visibility and retention before use.
A runner fleet can supply `CI_IMAGE_REPOSITORY` (a registry and repository
without a tag) and Docker authentication on each worker instead. The
workflow never sends its GitHub token to that registry. Image storage
is separate from raw measurement evidence.

By default jobs use GitHub-hosted Ubuntu 24.04 workers. For disposable
self-hosted Linux x64 workers, set the repository variable `BENCHMARK_RUNNER_PREFIX`.
The requested label is `<prefix>-<run ID>-<attempt>`. Provide Git, Docker
with Buildx, Node.js 22 or later, GNU tar and GNU coreutils. Isolate
workers from private networks. Dispatch inputs, provider IDs and logs
are public. No benchmark starts when a branch is pushed or merged.

### Image interface

1. The planning job runs the image once with the argument `plan` and networking
   disabled. Print a single UTF-8 JSON object (up to 64 KiB) to stdout, for
   example `{"providers":["extract-a","extract-b"],"tasks":50}`. Only
   `providers` reaches the matrix. Supply 1–256 unique public IDs, each up to
   100 characters. Start with a lowercase ASCII letter or digit, then use
   lowercase letters, digits, dots, underscores or hyphens. The suffix
   `-partial` is reserved. An invalid or failed plan stops the run.
2. Each ID gets one job, with up to six running at once. The same image
   receives two arguments, `smoke <provider>` or `full <provider>`.
   Each container runs as UID 10001 with 4 CPUs, 6 GiB of memory and 512 MiB
   of shared memory. The worker sets `WEBSTONE_IMAGE_ID` to the pinned image
   reference. No credentials or companion services are supplied.
3. Write the job identity to `/out/job.json` and evidence under `/out/run/`.
   Return zero for a completed collection, which can include failed cases.
   Return nonzero on execution failure and leave any partial evidence in place.

Start with a smoke check. Use `mode=full` only after checking the plan and
time budget. A dispatch runs every listed provider.

The offline plan has a 90-minute deadline. Full measurement jobs on
self-hosted runners selected by `BENCHMARK_RUNNER_PREFIX` have a 450-minute
job limit. Smoke jobs and GitHub-hosted jobs keep the 360-minute limit.
The runner can expire earlier. With managed storage, the job limit includes
setup and archiving. With temporary storage, collection keeps the
90-minute smoke and 200-minute full deadlines
so the worker can still export partial results before it disappears.
Each provider runs in its own job.
Allow time for the image pull, retries and evidence transfer. Once collection
ends, the launcher allows up to eight minutes for shutdown and archiving.

For local diagnostics, set `BENCHMARK_COLLECTION_SECONDS` to a positive
number of seconds to test timeout recovery. A setup timeout removes the
temporary containers. On a collection timeout the launcher stops the container and
stores completed output and a `timeout.txt` receipt in the `-partial` directory.
The manifest covers both files. The job fails even when archiving succeeds.
A Docker client failure produces a `client-error.txt` receipt instead.
Worker loss, cancellation or storage failure can still interrupt archiving.
Reconcile unfinished calls before retrying any failed provider.

### Evidence storage

By default the worker writes to a fresh temporary directory. These files expire
with the worker. To keep them on GitHub, explicitly select `upload_evidence`
when dispatching (or pass `-f upload_evidence=true`). Only do this for data
approved for publication, including partial responses. Download the artifacts
from the run page or with `gh run download RUN_ID`.

A runner may instead provide `CI_ARTIFACT_DIR`, an absolute, writable directory
dedicated to that job. The runner manages persistence, access and retrieval.
In this mode the workflow never uploads evidence to GitHub, even if requested.
An unavailable configured directory fails the job before collection.

With managed storage, the launcher takes a diagnostic copy of `/out` after
each ten minutes of waiting for the provider. The container keeps running.
If the worker disappears, look for a `*.partial.tar.gz` file in the job
directory. Its name includes its SHA-256. A copy may contain unfinished
writes or omit recent calls. Never score it. A failed copy leaves the previous
one in place and prints a warning. The final archive supersedes these copies.

Each archive includes `evidence.tar.gz` and `SHA256SUMS`.
Compare the digest to the job log, run `sha256sum -c SHA256SUMS` in that
directory and unpack trusted archives into separate empty directories.
Keep directories ending in `-partial` for diagnostics only. Ignore hidden
staging directories. Archives contain raw responses.

Compare the commit, image, dataset revision and mode in each `job.json`.
Use only complete full runs from the same batch for reporting. The workflow
does not publish results.
