# Contributing

Start with the [offline example](README.md#quickstart). Keep changes small and reuse the existing runner, scorer and renderer.

## Report a bug

Search existing issues, then use the [bug](.github/ISSUE_TEMPLATE/bug_report.md), [feature](.github/ISSUE_TEMPLATE/feature_request.md) or [evaluation task](.github/ISSUE_TEMPLATE/evaluation_task.md) template. Follow the destination repository's template for upstream reports.

- Show a minimal command/input, concrete expected output, actual response or error, and the pass/fail condition.
- Include versions, environment and observation date; hosted calls also need the mode and request ID. Distinguish current observations from saved evidence and confirmed causes from hypotheses.
- State the task's required content. Extra baseline output is not an acceptance requirement. Keep the key diagram visible; link or fold long evidence. Remove credentials and session data.
- Group evaluation findings under a report-linked Task with native sub-issues, failure counts and denominators. Separate deferred capabilities. Close items only after verifying the original failure.

## Choose a contribution

A category groups tracks. Each track contains benchmarks with a common goal. A method can compete on several benchmarks. Each result identifies the method, benchmark and version.

| Change | Where to start and what to include |
| --- | --- |
| Category | Reuse an existing category when possible. For a new one, open a website issue with the audience, question and tracks it covers. |
| Track | Explain why existing tracks cannot compare these methods fairly. Define the environment, input, output, timing and common metrics. Follow the [extension workflow](docs/spec.md#extending-webstone-and-the-website). |
| Benchmark | Propose the dataset revision by [dataset PR](docs/benchmarks.md#historical-bindings-and-new-revisions). Pin the accepted inputs and add positive and negative scoring controls. Nominate one shareable example ID and its exact input before testing, or explain why none can be shared. |
| Method | Follow [Add a method](#add-a-method). Include the runnable configuration, version and smoke test. Maintainers run and publish the first comparison. |
| Result or update | Use the [webstone-site submission guide](https://github.com/lexmount/webstone-site#for-agents). Include the method build, dataset and scorer revisions, configuration, counts, failures and evidence. Identify what changed since the previous run. |

### Record the same example

We strongly recommend one optional screen recording per method on each benchmark, including reruns. Before running, find the benchmark in the [website catalog](https://github.com/lexmount/webstone-site/blob/main/benchmarks/catalog.json). Use `example.taskId` or the designated `demoTaskId` when there is no example. If neither exists, propose a task before recording. Keep the same input, mode, seed and reset state across methods. Never pick a better-looking attempt after scoring.

Show the prompt, actions and final state at normal speed, including failures. For a CLI or API, show a sanitized terminal. Keep recording outside the timed path. Label a separate replay and exclude it from scores. Keep raw files private. Only share a reviewed, redacted clip with explicit permission for public release. Include the task ID, method, result edition and whether this was the measured attempt or a replay. Refresh the link on updates or omit it. A missing demo never blocks a result or replaces required evidence.

## Add a method

For changes spanning the harness and website, follow the [extension workflow](docs/spec.md#extending-webstone-and-the-website).

To get a new browser, provider or configuration on the leaderboard, open a PR here first. Name the track and benchmark, pin the version, document setup and include a smoke test with a sample input and expected output. Reuse an existing adapter with a runnable configuration whenever possible. If the interface needs an extension, explain why and follow the [provider contract](docs/provider-contract.md).

If Webstone already supports the exact setup, [request an evaluation](https://github.com/lexmount/webstone/issues/new) with the configuration and test command. You can link your own measurements for context. Leave the site catalog and first result to the maintainers.

After verifying the integration, maintainers run the benchmark with the same inputs, scorer and timing rules as the comparison group. They use that evidence to register the method and publish its first result through [webstone-site](https://github.com/lexmount/webstone-site/blob/main/docs/submitting-results.md). Contributors can submit updates for previously published methods through the usual result PR process.

## Make a change

Public instructions and dependencies must be self-contained and publicly
accessible. Describe supported interfaces and inputs directly; contributions
must not require knowledge of organization-specific systems.

The [repository specification](docs/spec.md) says where each kind of change belongs and which rules it must meet.

| Change | Owner |
| --- | --- |
| Provider or browser behavior | Existing execution modules; [provider contract](docs/provider-contract.md) |
| Public tasks and references | [Hugging Face datasets](https://huggingface.co/Lexmount); [benchmark boundaries](docs/benchmarks.md) |
| Scoring | Shared scorer and scenario regressions; never patch saved verdicts |
| New method or report instance | Registry/configuration and external evidence/profile; reuse the pipeline |
| Reusable logic | `src/harness/`; command scripts stay thin |

Test accepted and rejected scenarios. Preserve historical measurements and certificates. Keep instance-specific counts, hosts and prose in bound evidence, outside shared renderers.

Use absolute imports at module level. Local imports are appropriate for optional dependencies, runtime setup, cycles or test isolation. Preserve hash-bound scorer imports until their authorized revision. Text I/O names `encoding="utf-8"`.

Keep the [Chinese README](docs/README.zh-CN.md) aligned with setup and usage changes. Other guides need no duplicate translation. Reports use their [language contract](docs/report-hosting.md#report-languages).

### Review and merge

![Open a PR, fix CI and LexReview findings, mark it ready and request final review. Push fixes to the same PR before merge.](docs/assets/contributor-flow.png)

For a Webstone GitHub PR, finish your changes and check the latest CI and LexReview results. Mark the PR **Ready for review**. Anyone can then post this first line in **Conversation** without installing a plugin.

```text
@lexmount-maintainer review
```

Add context on the next line. If GitHub needs a maintainer to approve a workflow run, leave the PR open. Review waits for checks to pass. Push any fixes to the same branch. The original request still counts, so you only need to ask once.

For code and Hugging Face dataset PRs, identify who wrote the change and who can merge it. An independent reviewer with merge authority can merge the reviewed revision once the required checks pass. The author must not approve their own work and may merge it only with explicit owner authorization for that revision. Changing accounts or roles does not make the author independent.

Permission to submit a PR, publish a report or write to a repository does not by itself authorize a merge. Follow the [dataset revision rules](docs/benchmarks.md#historical-bindings-and-new-revisions) for dataset proposals.

### Text language

Project-authored identifiers, comments, docs, logs, errors and report interfaces use English as their source. Chinese report text comes from language catalogs.

External queries, tasks, references, responses and quotations keep their original language and bytes. The same applies to fixtures representing external text and hash-bound acceptance/audit inputs; language checks must exempt them. See [reference inputs](docs/reference-inputs.md).

## Update Web Fetch dependencies and methods

Pin datasets with `make pin-dataset DATASET=<track> REV=<full-HF-commit>`. It verifies main-history membership, archive and file hashes, then updates the lock and import bindings. Historical certificates retain their evaluator identities; see [benchmark editions](docs/benchmarks.md#benchmark-editions).

Register products in `src/harness/web_fetch/data/report-methods.json`; versions and run parameters come from evidence. See [method metadata](src/harness/web_fetch/README.md#report-method-metadata) and [adding a method](src/harness/web_fetch/README.md#adding-a-method-or-release).

## PR and commit titles

Use `<type>(<scope>): <summary>`; scope is optional. Types: `fix`, `feat`, `docs`, `refactor`, `test`, `perf`, `build`, `ci`, `chore`.

Write an English imperative describing the complete change, preferably within 72 characters, never over 100, and without a final period. Mark breaking changes with `!` and explain migration. Keep the PR title aligned with its final diff; do not rewrite shared history solely to rename commits.

Examples: `fix(scoring): require facts in the returned body`; `docs: shorten contribution guidance`.

The required `PR title` check validates new and edited PR titles before merge. Run `node scripts/check-pr-title.mjs "fix(scoring): require returned facts"` locally. Squash merges use the PR title as their commit subject.

## Run the checks

Use Python from `.python-version` and Node.js 22. Full checks also need [ShellCheck](https://github.com/koalaman/shellcheck#installing) and Playwright Chromium.

```bash
make setup-test
make ci
```

While editing, run the relevant checks:

```bash
make docs-check
make test-python TEST_PATHS=tests/web_search
make lint-check
make browser-check
make package-check
```

`make test-python` runs the Python suite in parallel, one worker per CPU; set `PYTEST_WORKERS=4` for a fixed count or `PYTEST_WORKERS=0` to run serially. `TEST_PATHS` selects tests; `PYTEST_ARGS` adds pytest options, such as `--durations=20`. Tests that need the Node packages skip locally until `npm ci` (part of `make setup-test`) installs them; CI always runs them. `make help` lists targets. Format selected files with `make format FILES="path.py ..."`.

CI checks the complete PR. Only README, contribution/security guidance, `AGENTS.md`, Markdown under `docs/`, and images under `docs/assets/` qualify for documentation-only checks. Other paths, unknown scope and release tags run full checks. Ordinary main pushes do not repeat PR checks. The required `Python 3.11` status rejects failed, cancelled or unexpectedly skipped jobs. See [workflow details](.github/workflows/README.md).

Each track's stage outputs (scored records, a digest of every report route, headings and table values) and its further report scenarios are pinned by baselines in `tests/baselines/`. Update them deliberately after an intended output change, and explain every baseline change in the PR description:

```bash
WEBSTONE_UPDATE_BASELINES=1 uv run --frozen --all-extras python -m pytest tests/baselines
```

For report delivery, use the track's [release gates](.agents/skills/benchmark-report/references/report-and-release.md#release-gates). Historical-input checks follow [reference inputs](docs/reference-inputs.md).

## Keep private data out of Git

Keep credentials, provider outputs, run directories, generated reports and private reviews outside Git. Preserve source attribution and redistribution rights; see [third-party content](THIRD_PARTY.md). A source archive excludes Git history, but deleting a file does not erase earlier commits.

## License

Contributions use [Apache License 2.0](LICENSE); contributors retain copyright. Preserve existing notices and third-party terms in [THIRD_PARTY.md](THIRD_PARTY.md).

## Software releases

Follow the [release guide](docs/releases.md). Version changes require an explicit human release request; code synchronization and report rebuilds do not authorize a bump or tag.

## Comparing results

Before a first run or refresh, note the intended case count and check the
relevant item below. Save outcomes as you go, including timeouts and failures.

- Browser Use: save executed and evaluable totals, exclusions, and whether
  scores use the first attempt or the best of several. Keep both rates when available.
- Web Fetch: record Main or Full content and the retry policy. If the scorer
  changes materially, compare the same saved responses before pooling scores.
- Search and SimpleQA: keep the scored query count separate from timing calls.
  Preserve the answer set and candidate pool for rescoring.
- Headless and WebMainBench: count only measured tasks. Check redirects on
  frozen pages before a full run.

For each new or updated method, put the final count against the expected
count and an evidence link in the PR's `## Comparability` section. Group
methods with identical coverage. Use `datasetDifference` for the scope note. For example,
“Both methods covered 50/50 tasks across two shifts, including two timeouts.”
Explain exclusions, retries or scoring changes that could affect the order.
A different operator, build or dataset label alone needs no investigation.

The [reviewer and maintainer](docs/references/review-guidelines.md#result-comparability)
check the comparison. Apply these checks on the next run. Leave older rows
alone unless there is evidence of a material problem.
