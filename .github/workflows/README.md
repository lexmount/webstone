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

## Web Fetch comparison

Dispatch `webfetch.yml` manually from a reviewed branch once the workflow is
on the default branch. Supply a reviewed Linux amd64 image built with the
[Web Fetch job interface](https://github.com/lexmount/webstone/pull/557).
The image contains all six providers, the frozen inputs and the scorer.
The selected Git branch supplies the workflow and launcher. The measured
revision comes from the image, so check its source commit before dispatch.

Provision six disposable Linux x64 workers for concurrent execution, using
the label `ci-docker-<run ID>-<attempt>`, Docker, GNU tar and OpenSSL 3.
Restrict egress to public destinations at the worker boundary. Set the
repository variable `WEBFETCH_RECIPIENT_PEM` to a public RSA X.509 certificate.
Keep its private key offline. Dispatch inputs and workflow logs are public.

```sh
gh workflow run webfetch.yml --ref "$BRANCH" -f image="$IMAGE@sha256:$DIGEST" -f mode=smoke
```

Start with a smoke check. Use `mode=full` for measurements only after checking
the plan and time budget. Each job runs the image's offline plan, then one
provider with 2 CPUs, 4 GiB of memory and 512 MiB of shared memory. Failed
jobs can be retried independently. A completed collection can include
failed cases. Interrupted jobs may have incomplete evidence.

Download the encrypted artifacts within seven days. In an empty directory
for each provider, decrypt a trusted result with OpenSSL 3:

```sh
openssl cms -decrypt -binary -inform DER -in evidence.cms -recip cert.pem -inkey key.pem | tar -xz
```

Compare the commit, image, dataset revision and mode in each `job.json`.
Use only complete full runs from the same batch for reporting. The workflow
does not publish results.
