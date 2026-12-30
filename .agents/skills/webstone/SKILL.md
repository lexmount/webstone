---
name: webstone
description: Integrate new leaderboard methods, prepare or resume Webstone evaluations, score saved evidence, build reports, submit leaderboard result PRs, or propose dataset updates. Use for the Webstone evaluation lifecycle, including public input verification and dataset proposals.
---

Before starting or resuming a run, [check the benchmark notes](https://github.com/lexmount/webstone/blob/main/CONTRIBUTING.md#comparing-results).
Save executed and scored counts separately. Record first vs best attempts
for agents and Main vs Full for fetches.
In `## Comparability`, give final/expected counts per method including failures,
link evidence and explain material differences. Keep partial runs unranked.

# Webstone workflow

Keep new Yours reports organization-only by default. Verify `mainAudience`
and preserve existing permissions on updates. A website submission never
authorizes anonymous access. Follow [report hosting](../../../docs/report-hosting.md#optional-sharing)
for public measurements with a restricted report.


Webstone is agent-oriented evaluation software. This skill plans the work; CLI commands execute existing deterministic owners. Do not invent a universal pipeline, infer scores from screenshots or substitute missing timing/cost with zero.

For a new or changed category, track, benchmark, dataset, method or result, follow the [extension workflow](https://github.com/lexmount/webstone/blob/main/docs/spec.md#extending-webstone-and-the-website). Identify the owning registry before changing a shared stage.
Before the first run or a refresh, check the [contribution guide](https://github.com/lexmount/webstone/blob/main/CONTRIBUTING.md#choose-a-contribution) and [site catalog](https://github.com/lexmount/webstone-site/blob/main/benchmarks/catalog.json). Strongly recommend an optional screen recording of the same `example.taskId` or `demoTaskId` for each method. Match the input, mode and seed. Keep raw captures private. Record the task, method, edition and measured or replay status for handoff. Refresh the demo with new results or omit it. Never reuse an earlier clip as current, include replays in scores or publish without explicit permission. Missing demos do not block results.

## New leaderboard methods

For listing requests, check published site results by method and configuration, including aliases. A catalog entry alone does not count. If the method has no published result, follow [Add a method](https://github.com/lexmount/webstone/blob/main/CONTRIBUTING.md#add-a-method). Prepare a Webstone integration PR with setup, pinned version and a runnable smoke test, or link an existing integration in an evaluation request. Stop before site submission. Self-reported scores can accompany the request.

Use the submission steps below for published methods or when acting for maintainers after their comparison run. Check the run evidence and integration link before first publication.

## Start and select

1. Inspect the user's goal and available evidence. Start at scoring or reporting if they already have compatible saved attempts. Determine the Track, benchmark, exact dataset commit, provider/model configurations, run or resume, requested scope and deliverables. `webstone tracks` and `webstone datasets list` print JSON from the installed lock without downloads or calls. The website's result edition, dataset revision and software version are distinct identities.
2. Check `webstone tracks`. If the CLI is missing or the installed release lacks this command, follow the [installation guide](https://github.com/lexmount/webstone/blob/main/docs/agent-workflows.md#install-software-and-skill) and use the source checkout if needed. Then open the selected track guide from the command output. For a checkout, read its AGENTS.md and the maintained benchmark-report skill before evaluation/report work. For a packaged installation, use a source checkout at the package's corresponding release tag when advanced code, profiles or reference assets are required; do not assume online main documentation matches an older installed version. Install only required optional extras and external browsers/sites. `--help` discovers the selected owner's actual flags; never guess a generic `--benchmark` or `--track` flag on a command that does not support it.
3. Freeze dataset/scorer IDs, task population, scopes, concurrency, retry policy, call budget, timers and billing units before expensive collection. Honor existing authorization; ask only for genuinely missing choices or permissions. Preflight a bounded sample, then run the existing owner. Save evidence outside Git under WEBSTONE_DATA_HOME or ~/.webstone, and preserve resumed cohorts.

## Prepare and run by Track

| Track | Recommended workflow |
| --- | --- |
| Web Fetch | Choose live URLs, frozen pages or the offline fixture. Follow the [Fetch guide](https://github.com/lexmount/webstone/blob/main/src/harness/web_fetch/README.md) for tools, credentials and scope. Reuse the target leaderboard’s verified scope. State the choice and evidence before collection and at delivery. Ask only about unresolved choices. Validate a sample, fetch with each configured method, then score the saved responses against the selected references. |
| Web Search | Pin the retrieval dataset and output layer, then configure the selected providers and credentials as in the [Search guide](https://github.com/lexmount/webstone/blob/main/src/harness/web_search/README.md). Preflight the selected profile, issue the same queries for each provider and score each selected output layer separately from saved responses. |
| Web Extract | Pin the inputs and field schema. For frozen pages used by remote methods, verify a matching public snapshot host, such as Cloudflare Pages or an existing HTTPS host, from the provider's network. Use original URLs for live-page suites. Follow the [Extract guide](https://github.com/lexmount/webstone/blob/main/examples/web_extract/README.md) to prepare inputs, plan and preflight, collect tool outputs, then score the extracted fields. |
| Browser Trajectory Replay | Select the recorded suite and browser versions. For WebArena-Verified, prepare reachable sites and test accounts, reset writable sites and check baseline readiness before replay. Use the guide for [WebArena](https://github.com/lexmount/webstone/blob/main/docs/webarena-fixed-trajectory-reproduction.md), [curated replay](https://github.com/lexmount/webstone/blob/main/examples/trajectory_replay/README.md), or [Headless Browser](https://huggingface.co/datasets/Lexmount/LexBench-Headless-Browser#execute-with-the-original-runner). Replay the same actions in each browser and score the recorded outcome with the suite's evaluator. |
| Browser Use (experimental) | Select the task suite, agent, model and browser. Prepare isolated target sites with the accounts and evaluator in the [Browser Use guide](https://github.com/lexmount/webstone/blob/main/examples/browser_use/README.md). Preflight logins and evaluation, reset task state, let each agent choose its actions, then score its outcome. |

Use the [CLI entry points](https://github.com/lexmount/webstone/blob/main/docs/agent-workflows.md#supported-entry-points) and each command’s `--help` for flags and extras.

For Moli on LexBench-Web-Fetch v5.0.0, use the [recommended category parameters](https://github.com/lexmount/webstone/blob/main/src/harness/web_fetch/MOLI.md).
The existing run stage selects them for registered inputs when the provider
configuration declares `moli 1.1.37` and does not disable native mode or complete
diagnostic logs. Users may override
whole categories in the provider configuration; freeze the effective settings
before calls and retain the native route receipts. Reproducing the original
Main-content experiment uses a 45-second caller deadline and at most one failure
retry. Keep input-media declarations and certification gates intact.

A changed scorer or reference reuses saved calls where possible. Never select retries for higher scores, overwrite historical verdicts or merge incomplete populations into a certified result. Retain denominator and source hashes. Keep all-call latency separate from success-only latency; retain actual charges, quoted intervals and missing cost separately.

## Benchmark contributions

Propose benchmark definitions through the public dataset PR boundary below.
Include independently sourced references and accepted/rejected controls that run
through the public preparation and scoring APIs. Keep input loading, scoring and
runnable synthetic examples available from this repository.

For [Browser Engine](https://github.com/lexmount/webstone/tree/main/examples/browser_engine), select the pinned upstream workloads and local releases through the track CLI. Compare complete rounds on one host. Keep the crawl timer, CPU seconds and peak RSS separate.
For CAPTCHA, distinguish backend acceptance, risk scores, page access and local
checks. Retain real acceptance receipts and unknown challenge observations;
disclose excluded broken fixtures.

## Report and share

Build only when requested, through the selected track's existing report/check/package stages. Web Fetch `webstone report RUN` rebuilds saved fixture/generic evidence; specialized profiles use the guide's current owner. Inspect HTML, evidence links, language, units, cost and latency; do not claim unavailable measurements. Report sharing requires an authorized host bound in that report's profile. Use its existing publish/verify command; never borrow another report's destination. A build is not a deployment. Return the inspected report path or verified live link and exact source identity.

## Submit leaderboard results

When the user asks to submit leaderboard scores, reuse the installed `submit-webstone-result` skill or install it from [webstone-site](https://github.com/lexmount/webstone-site/blob/main/.agents/skills/submit-webstone-result/SKILL.md) using the agent's skill installer. If there is no installer, copy that complete `SKILL.md` into `submit-webstone-result/` under the agent's skills directory. Open and follow it for this submission.

Produce the submission from the scored run with `webstone <track> export RUN_DIR --receipt RECEIPT --output report.json`, after the report is published; never type measured values. Hand it off with exact benchmark and participant versions, methods, and public evidence. The submission skill owns the result format, versioning and PR. It works with GitHub and Node.js. Submit only when asked. Check [merge authority](https://github.com/lexmount/webstone/blob/main/CONTRIBUTING.md#review-and-merge) separately.

## Update datasets

`webstone datasets fetch --help` restores pinned inputs. `webstone datasets propose --help` delegates to the shared definition publisher with explicit checkout, revision, output and optional HF --create-pr. The command cannot merge or tag. Hand the PR and commit hash to an independent reviewer with merge authority. If you wrote the change, you need explicit owner authorization to merge that revision and cannot approve it yourself. `webstone datasets pin --help` changes a Webstone checkout's selection only after the dataset input commit has been reviewed and merged; inspect the diff and propose a code PR. Explicitly select the target checkout with --root. Preserve immutable tags and frozen source/hash bindings. See [dataset revision rules](https://github.com/lexmount/webstone/blob/main/docs/benchmarks.md#historical-bindings-and-new-revisions). No automatic adoption of latest tags.

## Finish

Return selected inputs, run/scoring/report status, actual tests, PR/share URLs, review coverage and limitations. Distinguish planned, executed, reviewed, merged and deployed. Never create software tags or PyPI uploads from a dataset/result update; software release needs its separate maintainer-approved PR, tag and protected publishing workflow.
