<div align="center">

<img src="docs/assets/overview.png" alt="Webstone logo" width="640">

**English** · [简体中文](docs/README.zh-CN.md)

[![CI](https://github.com/lexmount/webstone/actions/workflows/ci.yml/badge.svg)](https://github.com/lexmount/webstone/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/code-Apache--2.0-51735b)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-356a91)](pyproject.toml)
[![Leaderboard](https://img.shields.io/badge/Leaderboard-webstone.lexmount.io-51735b)](https://webstone.lexmount.io)
[![Datasets](https://img.shields.io/badge/%F0%9F%A4%97-Datasets-ffd21e)](https://huggingface.co/Lexmount)

[Quickstart](#quickstart) · [Tracks](#evaluation-tracks) · [Approach](#evaluation-approach) · [Reports](#reports) · [Submit results](#submit-benchmark-results) · [Datasets and code](#datasets-and-code) · [Versions](#versions) · [Community](#community) · [Contributing](CONTRIBUTING.md)

</div>

**The touchstone for your agent’s web browsing.**

Webstone evaluates web tools, browsers and browser agents on repeatable tasks. Compare correctness, latency, resource use and recorded cost, with per-task evidence in the reports.

See the [Webstone leaderboard](https://webstone.lexmount.io) for published benchmark results and comparison reports.

See how Skydive and Freefall use desktop apps and respond to interruptions on [LiveStage](https://livestage.lexmount.io/).

## For agents

Copy this into your agent:

```text
Install and use the Webstone evaluation skill at https://github.com/lexmount/webstone/blob/main/.agents/skills/webstone/SKILL.md to evaluate [what you want to compare]. Check the designated example before running. A fresh recording for each method is strongly recommended but optional. Keep it private unless I authorize publication.
```

For manual setup, see [installing the software and skill](docs/agent-workflows.md#install-software-and-skill).

## Quickstart

With Python 3.11 or newer, install Webstone from [PyPI](https://pypi.org/project/webstone/) and run the offline example:

```sh
pip install webstone
webstone validate
webstone run --delay 0
```

In a fresh environment, pip installs the latest compatible PyPI release. Use `pip install --upgrade webstone` to upgrade an existing installation. See [installation options](docs/dependencies.md#install-webstone) to pin a release or try unreleased code from GitHub's `main` branch.

Open the report path printed in the terminal. The example has one expected pass and one expected failure. It needs no browser, Docker or API key.

Next, [try HTTP, Moli or Chromium on a local article](examples/web_fetch/README.md). The track guides cover adapters, credentials, and live evaluation commands.

### Commands

Tracks share stage names, but each exposes only the stages it supports. Use `webstone <track> --help` for its commands and preparation steps:

```text
webstone <track> run | score | report | check | package | publish | export
```

Tracks are `webfetch`, `web-search`, `web-extract`, `trajectory-replay`, `browser-use`, `browser-engine` and `captcha` (`webstone tracks` prints them as JSON). Web Fetch is the default track, so its stages also run at the top level (`webstone run` is `webstone webfetch run`). `score` recomputes scores from saved evidence; `webstone webfetch compose` writes a saved-matrix specification from several run directories. `make <stage> TRACK=<track> ARGS="..."` runs the same verbs. The [repository specification](docs/spec.md#command-surface) defines the stages and their artifacts.

For a resumable run through leaderboard submission and live verification, see [webstone workflow --submit-results](docs/agent-workflows.md#submit-and-verify-a-workflow-result).

## Evaluation tracks

Choose a workflow for its task contract, setup and runnable example.

| Track | Benchmarks and task suites | Guide |
| --- | --- | --- |
| Web Fetch | [LexBench-Web-Fetch](https://huggingface.co/datasets/Lexmount/LexBench-Web-Fetch), [LexBench-WebMainBench](https://huggingface.co/datasets/Lexmount/LexBench-WebMainBench), [LexBench-WCXB](https://huggingface.co/datasets/Lexmount/LexBench-WCXB) | [Local example](examples/web_fetch/README.md) · [Full guide](src/harness/web_fetch/README.md) |
| Web Search | [LexBench-Web-Search](https://huggingface.co/datasets/Lexmount/LexBench-Web-Search): scenario queries and [LexBench-SimpleQA-Verified](https://huggingface.co/datasets/Lexmount/LexBench-SimpleQA-Verified) retrieval tasks | [Local example](examples/web_search/README.md) · [Full guide](src/harness/web_search/README.md) |
| Web Extract | [LexBench-Web-Extract](https://huggingface.co/datasets/Lexmount/LexBench-Web-Extract): page-specific queries; [Zyte Product Extraction](https://huggingface.co/datasets/Lexmount/LexBench-Zyte-Product-Extraction): 140 product pages; [SWDE](examples/web_extract/README.md#swde-multi-domain-extraction): 800 pages from 80 sites; [Expanded SWDE](https://huggingface.co/datasets/Lexmount/LexBench-Expanded-SWDE), [NewsXLM](https://huggingface.co/datasets/Lexmount/LexBench-NewsXLM) and [LiveWeb-IE](https://huggingface.co/datasets/Lexmount/LexBench-LiveWeb-IE): independently versioned datasets for frozen-page and live-URL extraction | [Structured field extraction](examples/web_extract/README.md) |
| Performance & Standards | Blood Bench with the upstream Lightpanda demo and screenshot control | [Guide and offline example](examples/browser_engine/README.md) |
| CAPTCHA | Native service acceptance, risk scores, protected-page access and a fixed text demo, kept as separate populations | [Guide and offline example](examples/captcha/README.md) |
| Browser Trajectory Replay | [LexBench-Headless-Browser](https://huggingface.co/datasets/Lexmount/LexBench-Headless-Browser) scenarios; [curated fixed-action tasks](https://huggingface.co/datasets/Lexmount/LexBench-Trajectory-Replay) with explicit checks; [WebArena replay](https://huggingface.co/datasets/Lexmount/LexBench-WebArena-Replay) with the official evaluator | [Headless inputs and upstream runner](https://huggingface.co/datasets/Lexmount/LexBench-Headless-Browser#execute-with-the-original-runner) · [Curated suite](examples/trajectory_replay/README.md) · [WebArena replay](examples/trajectory_replay/public_webarena/README.md) |

Use these suites or [bring your own tasks](docs/benchmarks.md). Add browsers and tools through the existing [adapter contracts](docs/provider-contract.md).

Experimental [Browser Use](examples/browser_use/README.md) gives an Agent a task, lets it choose browser actions, and checks the recorded outcome with the task evaluator. It includes model and planning variation and is evaluated separately.

<details>
<summary>How each evaluation workflow runs</summary>

### Web Fetch

The reusable ten-method Web Fetch cohort is selected with `--providers configured --provider-config configs/providers.example.json`; shared defaults are 30 seconds per call and one failure retry. See the [provider contract](docs/provider-contract.md#selected-native-cohort).

```mermaid
flowchart LR
    A["Frozen HTML or URLs<br/>with references"]:::input --> B["Call tools<br/>or browsers"]:::run
    B --> C["Save responses, files<br/>and measurements"]:::evidence
    C --> D["Programmatic<br/>scoring"]:::score
    classDef input fill:#eff6ff,stroke:#60a5fa,color:#1e3a8a
    classDef run fill:#f5f3ff,stroke:#a78bfa,color:#4c1d95
    classDef evidence fill:#f0fdf4,stroke:#4ade80,color:#14532d
    classDef score fill:#fffbeb,stroke:#fbbf24,color:#78350f
```

### Web Search

```mermaid
flowchart LR
    A["Fixed queries<br/>Requirements and rubric"]:::input --> B["Call search tools<br/>Save native rankings<br/>and execution evidence"]:::run
    B --> D["Retrieval and<br/>source checks"]:::score
    B -. If graded .-> E["Relevance grades<br/>Human or opted-in LLM"]:::score
    D --> F["Programmatic<br/>metric aggregation"]:::score
    E --> F
    classDef input fill:#eff6ff,stroke:#60a5fa,color:#1e3a8a
    classDef run fill:#f5f3ff,stroke:#a78bfa,color:#4c1d95
    classDef evidence fill:#f0fdf4,stroke:#4ade80,color:#14532d
    classDef score fill:#fffbeb,stroke:#fbbf24,color:#78350f
```

Relevance grading is scoring; optional verification reviews the resulting evidence and scores.

### Browser Trajectory Replay

#### Headless scenarios and comparison reports

Headless scenario replay checks browser/driver compatibility on local fixtures. For retained Headless comparisons, the upstream runner owns execution and grading; Webstone builds reports from its results. The original benchmark also contains individual CDP and Web-platform probes, so not every task is a multi-step trajectory.

```mermaid
flowchart LR
    A["Local fixtures<br/>Fixed scenarios and driver bindings"]:::input --> B["Replay fixed actions<br/>through upstream drivers"]:::run
    B --> C["Save responses<br/>and measurements"]:::evidence
    C --> D["Inline checks<br/>Compatibility results"]:::score
    classDef input fill:#eff6ff,stroke:#60a5fa,color:#1e3a8a
    classDef run fill:#f5f3ff,stroke:#a78bfa,color:#4c1d95
    classDef evidence fill:#f0fdf4,stroke:#4ade80,color:#14532d
    classDef score fill:#fffbeb,stroke:#fbbf24,color:#78350f
```

#### WebArena

```mermaid
flowchart LR
    A["Self-hosted sites<br/>and starting state"]:::input --> C["Fixed Playwright<br/>replay"]:::run
    B["Qualified recordings<br/>and task revisions"]:::input --> C
    C --> D["Save responses,<br/>observations and HAR"]:::evidence
    D --> E["WebArena-Verified<br/>programmatic checks"]:::score
    classDef input fill:#eff6ff,stroke:#60a5fa,color:#1e3a8a
    classDef run fill:#f5f3ff,stroke:#a78bfa,color:#4c1d95
    classDef evidence fill:#f0fdf4,stroke:#4ade80,color:#14532d
    classDef score fill:#fffbeb,stroke:#fbbf24,color:#78350f
```

Task completion is checked in code, without an LLM judge.

#### Repository-curated tasks

```mermaid
flowchart LR
    A["Fixed tasks and actions<br/>Expected outputs"]:::input --> B["Fixed-action<br/>replay"]:::run
    B --> C["Save outputs<br/>and measurements"]:::evidence
    C --> D["Programmatic<br/>assertions"]:::score
    classDef input fill:#eff6ff,stroke:#60a5fa,color:#1e3a8a
    classDef run fill:#f5f3ff,stroke:#a78bfa,color:#4c1d95
    classDef evidence fill:#f0fdf4,stroke:#4ade80,color:#14532d
    classDef score fill:#fffbeb,stroke:#fbbf24,color:#78350f
```

</details>

## Evaluation approach

Webstone aims for stable, reproducible results and a controlled, trustworthy evaluation process. Three principles guide the evaluation.

1. **Prefer definite answers and programmatic scoring wherever possible, with minimal reliance on LLMs as judges**

    When a task has clear answers and acceptance criteria, use code to check the result and reduce variation from model judgment. This does not exclude LLM judges entirely: graded Web Search relevance is a suitable use, with an explicit rubric and retained scoring evidence and grades.

2. **Use direct tool calls and fixed actions for replay**

    Web Fetch and Web Search call tools directly; trajectory replay follows predetermined actions to check browser compatibility or website task completion. Participants follow the same task contracts, avoiding extra variation from LLM decisions and Agent planning. Each run retains its task inputs, code revisions and execution settings.

3. **Make results easy to review and verify**

    Use an LLM as a verifier to add a check of programmatic verdicts and their supporting evidence. Trigger verification only on request; it does not run by default. Generate local HTML reports with drilldown from aggregate metrics to every individual result, including raw responses, action traces, logs and scoring evidence. Reviewing every result manually is expensive, so reports must also support human sampling.

See [evaluation design](docs/benchmarks.md#evaluation-design) for detailed scoring and verification requirements.

## Reports

Results and evidence are saved locally under `~/.webstone/runs/`; use `--output ./fixture-run` to choose a new directory. HTML reports include comparisons, task results, full responses and failure evidence. Local evaluation, scoring and HTML inspection need no Yours account or publishing authorization.

In the Quickstart’s Web Fetch workflow, `run` builds a local report by default. Add `--no-report` to save results without HTML; `score --no-report` updates scores without rebuilding HTML. Save to a new directory, then build or rebuild the report from saved evidence without repeating calls:

```sh
webstone run --delay 0 --no-report --output ./fixture-run
webstone report ./fixture-run
```

This example defaults to English; add `--language zh` for Chinese. A rebuild keeps the saved language unless overridden. See [report languages](docs/report-hosting.md#report-languages) for other formats.

### Optional sharing

When sharing is requested and publication is authorized, open Yours ([Global .com](https://yours.lexmount.com/artifact-site) · [China .cn](https://yours.lexmount.cn/artifact-site)), install the skill offered there, and follow it to publish the local report and choose who can access it. Uploading is a separate action; creating a local report does not publish it.

Scoring code ships with Webstone; dataset commits and file hashes are selected in [the data lock](src/harness/benchmarks/data-lock.json). Each report records its Webstone build and selected benchmark edition. See [versioning](docs/benchmarks.md#benchmark-editions) for comparison rules, [reference inputs](docs/reference-inputs.md) for historical data, and the [report guide](docs/report-hosting.md) for local builds and formal releases.

<details>
<summary>Report drilldown, rebuilding and sharing</summary>

```mermaid
flowchart LR
    A["Saved results<br/>and evidence"]:::evidence -->|Optional build / rebuild| B["Local HTML report"]:::run
    B --> C["Drill down to each result<br/>Responses · actions · logs"]:::evidence
    B -. Requested and authorized .-> D["Share through<br/>Yours"]:::evidence
    A -. On request .-> V["LLM verifier"]:::score
    V -. Review findings .-> B
    classDef input fill:#eff6ff,stroke:#60a5fa,color:#1e3a8a
    classDef run fill:#f5f3ff,stroke:#a78bfa,color:#4c1d95
    classDef evidence fill:#f0fdf4,stroke:#4ade80,color:#14532d
    classDef score fill:#fffbeb,stroke:#fbbf24,color:#78350f
```

Verification adds review findings and does not automatically replace scores.

</details>

## Submit benchmark results

[Choose a contribution](https://github.com/lexmount/webstone/blob/main/CONTRIBUTING.md#choose-a-contribution). For each method, we strongly recommend recording the designated example before submitting or updating results. The demo is optional. Keep raw recordings private.

For a method’s first leaderboard entry, [contribute the integration here](CONTRIBUTING.md#add-a-method). Maintainers run the comparison and publish the first result. For a previously published method, [submit updated measurements and public evidence](https://github.com/lexmount/webstone-site/blob/main/README.md#for-agents).

## Datasets and code

Use **LexBench-Web-Fetch (LB-WF)** on first mention and **LB-WF** in subsequent text, tables and charts. `LB` stands for LexBench. When reporting results, cite the dataset URL and revision. Credit third-party sources by their original names.

<details>
<summary>Hugging Face datasets</summary>

These datasets supply Webstone's versioned tasks, acceptance contracts and reference inputs.

| Dataset | Short name | Role |
| --- | --- | --- |
| [LexBench-Web-Fetch](https://huggingface.co/datasets/Lexmount/LexBench-Web-Fetch) | **LB-WF** | Versioned Web Fetch tasks, acceptance contracts and reference bindings |
| [LexBench-Web-Search](https://huggingface.co/datasets/Lexmount/LexBench-Web-Search) | **LB-WS** | Scenario search queries and source references; factual QA is provided by SimpleQA Verified |
| [LexBench-WebMainBench](https://huggingface.co/datasets/Lexmount/LexBench-WebMainBench) | **LB-WMB** | Reference-corrected WebMainBench tasks and correction provenance |
| [LexBench-SimpleQA-Verified](https://huggingface.co/datasets/Lexmount/LexBench-SimpleQA-Verified) | **LB-SQAV** | Length-qualified SimpleQA Verified retrieval tasks, with original answers |
| [LexBench-WCXB](https://huggingface.co/datasets/Lexmount/LexBench-WCXB) | **LB-WCXB** | Source-qualified frozen extraction inputs and references |
| [LexBench-Headless-Browser](https://huggingface.co/datasets/Lexmount/LexBench-Headless-Browser) | **LB-HB** | Executable CDP, driver and web-platform tasks; scenario specifications retained as source inputs |
| [LexBench-Trajectory-Replay](https://huggingface.co/datasets/Lexmount/LexBench-Trajectory-Replay) | **LB-TR** | 30 tasks written in Webstone for live public websites, with fixed actions and exact checks |
| [LexBench-WebArena-Replay](https://huggingface.co/datasets/Lexmount/LexBench-WebArena-Replay) | **LB-WAR** | Full official task catalog; smaller replay editions retained as versioned source inputs |
| [LexBench-Zyte-Product-Extraction](https://huggingface.co/datasets/Lexmount/LexBench-Zyte-Product-Extraction) | **LB-ZPE** | Frozen product pages with price, SKU and stock references |
| [LexBench-SWDE](https://huggingface.co/datasets/Lexmount/LexBench-SWDE) | **LB-SWDE** | Multi-domain frozen-page field extraction from SWDE |
| [LexBench-Expanded-SWDE](https://huggingface.co/datasets/Lexmount/LexBench-Expanded-SWDE) | **LB-ESWDE** | Expanded SWDE field-extraction sample |
| [LexBench-NewsXLM](https://huggingface.co/datasets/Lexmount/LexBench-NewsXLM) | **LB-NXLM** | Multilingual news-page field extraction |
| [LexBench-LiveWeb-IE](https://huggingface.co/datasets/Lexmount/LexBench-LiveWeb-IE) | **LB-LWIE** | Record and list extraction from live websites |

Webstone wrote the 30 public-web replay tasks. Headless scenario designs informed some interactions; its executable cases and WebArena's tasks are not included in that suite. The task JSON fixes actions and expected outputs, while the target websites remain live.

</details>

<details>
<summary>Evaluation code and upstream sources</summary>

Web Fetch and Web Search scoring code lives in this repository under [src/lexbench_webfetch/](src/lexbench_webfetch/) and [src/lexbench_websearch/](src/lexbench_websearch/). Install and run it through the quickstart above.

| Component | Purpose | Code or source |
| --- | --- | --- |
| Headless Browser | Original CDP, driver and local-fixture runner | [Original repository](https://github.com/lexmount/Lexbench-Headless-Browser) |
| WebMainBench | Pinned extraction scorer and upstream attribution | [Maintained fork](https://github.com/lexmount/WebMainBench/tree/lex-main) · [Upstream](https://github.com/opendatalab/WebMainBench) |
| WebArena-Verified | Official evaluator for replay and experimental Agent integration | [Maintained fork](https://github.com/lexmount/webarena-verified/tree/lex-main) · [Upstream](https://github.com/ServiceNow/webarena-verified) |
| WCXB | Original data source for the qualified HF edition | [Upstream](https://github.com/Murrough-Foley/web-content-extraction-benchmark) |

[Dependency sources and pins](docs/dependencies.md) cover Playwright, extraction libraries and supporting runtimes. [Third-party notices](THIRD_PARTY.md) cover attribution and data rights. Cite the benchmark and upstream data used alongside Webstone.

</details>

<details>
<summary>Browsers and tools</summary>

| Project | Type | Use |
| --- | --- | --- |
| [Moli](https://github.com/lexmount/moli) | Browser | Evaluated through the same task contracts as other participants |
| [WebFetch CLI](https://github.com/lexmount/webfetch-cli) | CLI client | Calls the Lexmount WebFetch service |
| [CowAgent](https://github.com/zhayujie/CowAgent) | Agent framework | Web Fetch tool baseline and experimental Agent integration |
| [OpenClaw](https://github.com/openclaw/openclaw) | Agent framework | Web Fetch tool baseline and experimental Agent integration |
| [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) | Agent framework | Web Fetch tool baseline and experimental Agent integration |

</details>

## Versions

Published versions, changes and dependency snapshots are listed in [GitHub Releases](https://github.com/lexmount/webstone/releases). See [version rules](docs/releases.md) for release policy and report provenance.

## Contribute

Read [CONTRIBUTING](CONTRIBUTING.md) for code ownership, tests and PR conventions, or [open an issue](https://github.com/lexmount/webstone/issues) with a reproducible example.

Keep the conversation in the issue or pull request. If you need to discuss something privately, leave a public contact email there and a maintainer will email you. Never post credentials.

```sh
make setup-test
make ci
```

[Specification](docs/spec.md) · [Architecture](docs/architecture.md) · [Security](SECURITY.md) · [Third-party content](THIRD_PARTY.md) · [Apache 2.0](LICENSE)

## Community

Projects and GitHub stars as of 2026-12-30 · [Research prompt](docs/community-research.md)

| Use case | Project and source | Type | How it uses Webstone or LexBench |
| --- | --- | --- | --- |
| **Page reading** | [All-Crawl-System](https://github.com/ratneshdagli/All-Crawl-System/blob/5e3313251a71cad242572a005dd98700f1156171/benchmarks/lexbench_score.py) [★ 0](https://github.com/ratneshdagli/All-Crawl-System) | Web toolkit | Scores saved pages against Webstone’s main content requirements. |
|  | [oh-my-pi](https://github.com/can1357/oh-my-pi/commit/4ff706c0e8be1d9c7349fca9f66944db3f98910b) [★ 42,242](https://github.com/can1357/oh-my-pi) | Coding agent | Switched to full-page reading after 18 of 30 pages passed, up from 8. |
|  | [Lightpanda](https://github.com/lightpanda-io/browser/pull/5364) [★ 44,102](https://github.com/lightpanda-io/browser) | Browser engine | Fixed missing iframe text in Markdown and semantic trees after failed Webstone tests. |
|  | [Moli](https://github.com/lexmount/webstone/pull/494) [★ 25,725](https://github.com/lexmount/moli) | Browser engine | Contributed eight Web Fetch profiles for Moli 1.1.31, one per task category. |
|  | [pageon](https://github.com/hupe1980/pageon/commit/90c0c159d7f735238fef82ea24cea6e8d72eec3b) [★ 1](https://github.com/hupe1980/pageon) | Browser engine | Runs pageon and Chromium side by side with the same Webstone scorer. |
| **API evaluation** | [Diting](https://github.com/lexmount/webstone/pull/537) [★ 30](https://github.com/yinnho/diting) | Browser engine | Added self-hosted search and proposed separate Main and Full Web Fetch runs. [#571](https://github.com/lexmount/webstone/issues/571) |
|  | [EveryInfra](https://github.com/lexmount/webstone/pull/579#measurement-report) | Web API | EveryInfra Web returned 540 useful results in 745 slots. Read passed 102 of 530 tasks. [#568](https://github.com/lexmount/webstone/issues/568) |
|  | [TinyFish](https://github.com/lexmount/webstone/pull/576#measurement-report) | Web API | TinySearch returned 610 useful results in 745 slots and found labeled sources for 558 of 831 questions. [#569](https://github.com/lexmount/webstone/issues/569) |
|  | [MrScraper](https://github.com/lexmount/webstone/pull/473) | Web API | Added a JSON adapter and requested product extraction tests on Zyte and SWDE. [#567](https://github.com/lexmount/webstone/issues/567) |
| **Browser compatibility** | [Webfold](https://webfold.ai/benchmarks/browser-compatibility/) [★ 2](https://github.com/webfold-ai/webfold) | Browser engine | Passed 1,925 of 1,928 LexBench compatibility tests. Chrome passed all on the same host. |
|  | [Clearcote](https://github.com/lexmount/webstone/pull/560) [★ 338](https://github.com/clearcotelabs/clearcote-browser) | Browser engine | Local replay check with Chromium. Both passed 25/30 locally and 27/30 in Docker. [#570](https://github.com/lexmount/webstone/issues/570) |
| **Engineering** | [agents.nix](https://github.com/sudosubin/agents.nix/pull/309333) [★ 26](https://github.com/sudosubin/agents.nix) | Package manager | Updated the Webstone agent skill from 0.12.0 to 0.13.0 for Nix users. |
|  | [TristanIsK](https://github.com/lexmount/webstone/pull/559) | Contributor | Enabled benchmark runs to build and reuse images from experiment branches. |
|  | [DX39062](https://github.com/lexmount/webstone/pull/538) | Contributor | Fixed early timeouts when replay waits for text to appear. |
| **Method reuse** | [LiveStage](https://github.com/lexmount/livestage/blob/main/README.md) [★ 10](https://github.com/lexmount/livestage) | Benchmark framework | Uses Webstone’s scheduler and report template for Lexmount’s desktop agent evaluations. |
|  | [AI-Skills](https://github.com/luotiandong799-coder/AI-Skills/blob/64b3015ab0bfd4730362c5847989683ae72f8c47/research/web-scrape/SKILL.md) [★ 1](https://github.com/luotiandong799-coder/AI-Skills) | Agent skill | Checks request success, page validity and content completeness separately. |
| **News** | [The Primary](https://theprimary.com/ai-tech/2026-12-28/web-requests-returning-success-codes-often-deliver-empty-pages-to-automated-agents#arthist) | News outlet | Dec 28 · Explained why HTTP 200 can hide missing content in 532 Web Fetch tasks. |
|  | [Data Phoenix](https://dataphoenix.info/news/lexbench-web-fetch-moli-chromium-browser-tests) | News outlet | Covered the 90-task gap between Moli and Chromium despite equal request success rates. |
|  | [Agents Report](https://www.agents-report.net/lexbench-web-fetch-agent-browser-benchmark/) | Technical blog | Explained the eight Web Fetch task categories for browser agents. |
|  | [aixai.ru](https://aixai.ru/blog/lexbench-web-fetch/) | Technical blog | Used Web Fetch to explain how to check the content an agent receives. |
| **Citations** | [Benchmark Almanac](https://github.com/brianlzhou/benchmark-almanac/pull/1005) [★ 13](https://github.com/brianlzhou/benchmark-almanac) | Benchmark catalog | Compiled published LexBench results and separated changes in scoring from new runs. |
|  | [ScrapingBee](https://www.scrapingbee.com/blog/moli-headless-browser/) | Technical blog | Cited LexBench results in a guide to switching browsers for web scraping. |
|  | [OSU NLP](https://github.com/OSU-NLP-Group/GUI-Agents-Paper-List/blob/ce485551a215a1590076b8b3b83b3173f04e9eaf/adjacent.yaml) [★ 947](https://github.com/OSU-NLP-Group/GUI-Agents-Paper-List) | Research index | Indexed the Web Fetch paper and dataset for GUI agent researchers. |
|  | [FrontierMiningAI](https://github.com/FrontierMiningAI/ai-benchmarks/commit/68f9efc63e0cde9d6c453fa868613ee30e934103) [★ 0](https://github.com/FrontierMiningAI/ai-benchmarks) | Benchmark catalog | Added LexBench-Web-Fetch and linked its Hugging Face dataset. |
|  | [BiModalDesign](https://github.com/jgoldfoot/BiModalDesign/pull/207) [★ 2](https://github.com/jgoldfoot/BiModalDesign) | Research digest | Used the paper to explain why a successful request can return unusable content. |
|  | [Fodev JEO](https://akillness.github.io/posts/moli-benchmark-provenance-audit/) | Technical blog | Traced Moli’s compatibility and resource figures to tests with different sample sizes. |

## Cite Webstone

For LexBench-Web-Fetch, cite the [benchmark paper](https://arxiv.org/abs/2612.28703).

```bibtex
@preprint{lexbenchwebfetch2026,
  title = {LexBench-Web-Fetch: A Live-Web Content Acquisition Benchmark for Agent-Oriented Browsers and Web Tools},
  author = {Siqi Mai and Chao Bian and Baohan Mi and Linkai Liang},
  year = {2026},
  eprint = {2612.28703},
  archivePrefix = {arXiv},
  url = {https://arxiv.org/abs/2612.28703},
}
```
