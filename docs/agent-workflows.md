# Agent workflows

Webstone runs through its CLI without an agent runtime. Choose the track and benchmark contract first. `webstone workflow` runs a declared sequence of maintained stages and saves its progress; the optional skill helps prepare that plan. Arbitrary reports do not automatically become leaderboard scores.

## Unattended workflows

Save a workflow profile outside Git and run:

```sh
webstone workflow --profile /path/to/workflow.json --output /path/to/run
```

This credential-free example collects the offline Web Fetch fixture and builds its report:

```json
{
  "schema": "webstone_workflow/1",
  "track": "webfetch",
  "stages": [
    {
      "id": "collect", "command": "run",
      "args": ["--delay", "0", "--no-report", "--max-failure-retries", "0", "--output", "{run}/calls"],
      "inputs": [], "outputs": ["calls/results.jsonl"], "timeout_seconds": 60
    },
    {
      "id": "report", "command": "report", "args": ["{run}/calls"],
      "inputs": ["calls/results.jsonl"], "outputs": ["calls/report/reliability.json"], "timeout_seconds": 60
    }
  ]
}
```

Commands must belong to the selected track's stage registry. `{run}` expands to the output directory. Input and output artifact names are relative to that directory. Declare immutable files or directories that establish each stage's completion, including its status receipt when available. Declare the complete report directory so resume verifies HTML and assets as well as its manifest. Publication owners retain their own mutable target profiles and transaction journals; do not list those as immutable outputs. Set realistic stage deadlines for a full run.

The workflow locks its output, freezes the profile, bounds child processes and records stage status in `workflow-state.json`. Run the same command after an interruption: completed stages are skipped only after their declared hashes verify. The incomplete stage runs again through its existing owner, so select collection commands that support evidence-preserving resume. Changed inputs or completed artifacts cause a nonzero exit. Stage logs remain beside the state file. A service manager may restart the same command after a host reboot; no agent is required.

Stages and service-restart commands save process ownership before launch. Resume stops
surviving commands before starting another attempt. Linux receipts include the boot ID:
a confirmed reboot clears obsolete process ownership, while missing boot information
keeps the normal cleanup checks. Journal updates sync the file and its parent directory.

A stage's outputs must not contain, replace or sit inside an input or an earlier output.
Later stages may read earlier outputs. Invalid path overlaps are rejected before any calls.
After each command, the runner checks saved inputs and earlier outputs before recording success.
New journals use `webstone_workflow_state/2`, whose artifact hashes distinguish files
from directories. Resuming a version 1 journal retains its original hash contract.

For a real comparison, list admission, environment preparation, collection, scoring or acceptance validation, report, check and package stages in dependency order. Shared writable sites require sequential method stages. Use the existing reset owner before each method when the protocol requires it; never add per-task resets during resume. Credentials remain in the repository `.env` and are not embedded in the plan.

Hosted Browser Trajectory Replay supports a bounded restart/readiness policy through `catalog-run --runtime-recovery`; see the [replay protocol](trajectory-replay-protocol.md#unattended-hosted-collection). Add its `--status-receipt` output to the workflow's completion artifacts. Publication additionally requires `workflow --publish` and a host-bound publication profile. Independent result review remains opt-in. An explicitly selected report profile with `independent_result_review_scope: "none"` builds from machine scores and saved errors without a reviewer; requested failure review retains its evidence-bound release gate.

### Submit and verify a workflow result

Use one workflow per leaderboard result. Include the track's collection, scoring,
review, correction and report checks in the profile as needed. For example, Web
Search exposes `review`, and Web Fetch exposes `review-anomalies` and
`content-rescore`. Resolve findings against saved evidence before submitting.
When a correction changes a completed stage's inputs, use a new output directory
and reference the saved calls. Keep the original evidence intact.

To publish a checked Yours report, include the track’s publication stage and pass
`--publish`. Keep an organization-only report restricted. For scores alone, first
place the [approved measurement table](https://github.com/lexmount/webstone-site/blob/main/docs/submitting-results.md#restricted-reports)
in the merged Webstone integration PR. Finish the profile with an export like this
one, replacing `123` with that PR number and `calls` with the scored run directory.

```json
{
  "id": "export", "command": "export",
  "args": ["{run}/calls", "--measurement-pr", "123", "--output", "{run}/result.json"],
  "inputs": ["calls/results.jsonl"], "outputs": ["result.json"], "timeout_seconds": 60
}
```

For Web Search, add `--benchmark` and the selected benchmark ID to the export
arguments when the run holds multiple benchmarks. To link an explicitly authorized
public report instead, replace `--measurement-pr 123` with `--receipt PATH` and pass
`--public-report-request "PUBLIC SUMMARY"` to the workflow.

Run without `--submit-results` to inspect the export locally. When authorized,
add the flag to submit the final export through the existing results client.
For a new method, supply `--provider-url ID=https://example.org` as needed.

```sh
webstone workflow --profile /path/to/workflow.json --output /path/to/run --publish --submit-results
```

The workflow saves the site PR in `workflow-state.json`. Exit 3 means the PR is
open (`waiting_for_review`) or the merged data is not yet live
(`waiting_for_deployment`). Follow the site's review and release process. Repeat
the same command to check progress without repeating completed stages or opening
a second PR. A closed, unmerged PR or a different merged result fails the run.
Exit 0 with `--submit-results` means the exported measurements match the merged
result and the website serves that version. The command never approves a PR,
creates a release tag or changes report access.

## Install software and skill

In a Python 3.11+ virtual environment, install the CLI and copy the skill to your agent’s skills directory:

```sh
pip install --upgrade webstone
webstone skills install --directory "$HOME/.codex/skills"
```

`webstone` is the CLI shipped by the Python package. The skill installer copies the packaged, version-matched skill offline. It refuses an existing `webstone` destination instead of overwriting user instructions. Inspect/remove or back up an older installation deliberately before upgrading. Other agents can select their supported skills root with `--directory`.

If your installed release predates these commands, use a source checkout that contains the skill:

```sh
git clone https://github.com/lexmount/webstone.git
cd webstone
uv sync --frozen
uv run --frozen webstone skills install --directory "$HOME/.codex/skills"
uv run --frozen webstone tracks
```

Ask the installed **webstone** skill to select and perform the desired workflow. In a checkout, use `uv run --frozen` for repository Python, and read `AGENTS.md` plus the maintained `benchmark-report` skill. Advanced profiles, examples, environment setup and some external reference assets still require a source checkout at the corresponding software release tag. Installing a wheel does not install browsers, Docker sites, provider accounts or evaluation data. Do not use newer main instructions as evidence that an older package supports a stage.

## Supported entry points

All routes below reuse existing implementations. `--help` is the argument authority. Optional extras are installed with `pip install 'webstone[EXTRA]'` after publication or `uv sync --frozen --extra EXTRA` in a checkout; each selected provider may need additional dependencies.

| Task | CLI | Boundary |
| --- | --- | --- |
| Discover Tracks and benchmarks | `webstone tracks` | JSON capability/guide index plus exact dataset pins and suites; no calls or downloads |
| Inspect pinned dataset selections | `webstone datasets list` | Local package lock; readable tags never override exact commits |
| Fetch/repair selected inputs | `webstone datasets fetch --help` | Existing hash-verified dataset cache owner; downloads only on invocation |
| Web Fetch | `webstone webfetch run`, `score`, `report`, `check`, `package`, `publish`; extras `validate`, `accounts` and specialized cohorts | Generic fixture/native workflow; the same commands also run without the `webfetch` prefix |
| Web Search | `webstone web-search run`, `report`, `check`, `publish`, `export`; extras `visual`, `judge`, `review` | Profile-bound collection/scoring; judge/review are explicit operations, not hidden automatic review |
| Web Extract | `webstone web-extract run`, `score`, `report`, `check`, `package`, `publish`; extras such as `prepare`, `plan`, `preflight`, `host` | `web-extract-eval` extra and declared references |
| Browser Trajectory Replay | `webstone trajectory-replay run --benchmark <name>`, `report`, `check`, `package`, `publish`; extras such as `qualification`, `catalog-run`, `visual` | Fixed trajectories stay model-free |
| Browser Use | `webstone browser-use run`, `report`, `check`, `package`, `publish`; extras `visual`, `review` | Experimental; model, isolated sites and `browser-use-eval` dependencies required |
| Local report rebuild | Selected track's report/check commands | Reuses saved evidence; does not execute provider calls or share publicly |
| Share a report | Selected track's publish/verify commands | Requires an explicitly selected, authorized host/profile and live verification |
| Leaderboard results | [Site submission skill](https://github.com/lexmount/webstone-site/blob/main/.agents/skills/submit-webstone-result/SKILL.md) | Public result-only PR to webstone-site; never direct main writes |
| Dataset proposal | `webstone datasets propose --help` | Existing dataset publisher; explicit source checkout/revision; `dataset-publish` extra for HF PR upload; never merges PRs |
| Adopt a dataset commit | `webstone datasets pin --help` | Explicit `--root` Webstone checkout, inspected diff and code PR after data review |

Every track answers `webstone <track> <stage>` with the fixed stages `run`, `score`, `report`, `check`, `package`, `publish` and `export` it declares (`STAGES` in its `cli.py`, a `harness.adapters.TrackStages`), plus its own extras; `webstone <track> --help` lists them. The default root `webstone run` remains Web Fetch for compatibility. Track-prefixed routes do not reinterpret existing flags. `tracks` lists independently selected datasets, not a claim that every stage is fully automated or available in the base package.

## A bounded first run

The offline Web Fetch fixture has one expected pass and one expected failure, and needs no service credentials:

```sh
webstone validate
webstone run --delay 0 --output /tmp/webstone-fixture
webstone report /tmp/webstone-fixture
```

Use a new output path; never overwrite existing evidence. Synthetic fixture results are not leaderboard submissions. For real work, select the track guide returned by `webstone tracks`, freeze the task population, providers/models, timer boundaries, retries, concurrency, input/scorer hashes and cost source, and validate a bounded sample before expensive collection. Preserve failed-call timing and unavailable costs. Keep data under `WEBSTONE_DATA_HOME` or `~/.webstone`, outside Git. A report or scoring revision reuses saved evidence whenever possible; never collect new calls just to improve a rank.

## Submit and maintain

For a new method, follow [Add a method](../CONTRIBUTING.md#add-a-method) and let maintainers run and publish the first comparison. For updates, use the [site submission skill](https://github.com/lexmount/webstone-site/blob/main/.agents/skills/submit-webstone-result/SKILL.md) to prepare a result edition from the current catalog and open a fork PR with public evidence. Git, GitHub, and Node.js are enough. To submit a Webstone run, `webstone <track> export` writes the submission from its scored results and publication receipt; the [CLI reference](result-submissions.md) covers export, validation and submission.

Dataset definitions belong in Hugging Face PRs. `datasets propose` may build a local bundle or open an HF PR with `--create-pr`; it cannot merge it or release tags. Review and merge data first, then propose a new exact pin through a Webstone code PR. Software, dataset, result and report versions remain independent. No result/dataset operation authorizes a software release.

## Release and installation boundary

Prepare and review code first. After merge and full CI on that exact main commit, a maintainer creates the approved annotated `vMAJOR.MINOR.PATCH` tag. Pushing that tag starts [publish-pypi.yml](../.github/workflows/publish-pypi.yml). Metadata/tag/main-CI gates run before the protected `pypi` environment and OIDC upload. Configure [Trusted Publishing](pypi-publishing-setup.md), approve the protected deployment, then verify the PyPI files, attestations and clean installation. The PyPI owner may be a personal account; author/repository remain Lexmount. Never claim upload succeeded from a wheel build alone.
