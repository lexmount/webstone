<div align="center">

<img src="assets/overview.png" alt="Webstone 标志" width="640">

[English](../README.md) · **简体中文**

[![CI](https://github.com/lexmount/webstone/actions/workflows/ci.yml/badge.svg)](https://github.com/lexmount/webstone/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/code-Apache--2.0-51735b)](../LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-356a91)](../pyproject.toml)
[![Leaderboard](https://img.shields.io/badge/Leaderboard-webstone.lexmount.io-51735b)](https://webstone.lexmount.io)
[![Datasets](https://img.shields.io/badge/%F0%9F%A4%97-Datasets-ffd21e)](https://huggingface.co/Lexmount)

[快速开始](#快速开始) · [评测流程](#评测流程) · [设计原则](#设计原则) · [报告](#报告) · [提交结果](#提交评测结果) · [数据集与代码](#数据集与代码) · [版本](#版本) · [Community](#community) · [参与贡献](../CONTRIBUTING.md)

</div>

**Agent 网页浏览的试金石。**

Webstone 用可重复的任务评测 Web Tools、浏览器和自主操作网页的 Agent，对比正确性、耗时、资源占用和已记录的成本。报告可以逐条查看结果和证据。

<p align="center">
<a href="https://webstone.lexmount.io/?track=webextract"><img src="assets/webextract-overview.svg" width="49%" alt="Web Tools · Web Extract — Oxylabs JSON, Firecrawl, Crawl4AI"></a>
<a href="https://webstone.lexmount.io/?track=webfetch"><img src="assets/webfetch-overview.svg" width="49%" alt="Browsers · Web Fetch — Diting, Moli, Chromium"></a>
</p>

[Webstone 榜单](https://webstone.lexmount.io) · 2026-12-31 · 各轴越靠外越好。点击图表可切换产品、查看分数。

[LiveStage](https://livestage.lexmount.io/zh) · 让电脑操作智能体在实时交互任务中同台竞技。

## 面向 Agent 的入口

复制下面这句话发给你的 Agent：

```text
请安装并使用 https://github.com/lexmount/webstone/blob/main/.agents/skills/webstone/SKILL.md 里的 Webstone 评测 Skill，帮我评测［想比较的工具或模型］。
```

手动安装见[软件和 Skill 安装说明](agent-workflows.md#install-software-and-skill)。

## 快速开始

使用 Python 3.11 或更新版本，从 [PyPI](https://pypi.org/project/webstone/) 安装 Webstone，再运行离线示例：

```sh
pip install webstone
webstone validate
webstone run --delay 0
```

在新环境中，pip 会安装 PyPI 上兼容的最新正式版。已有安装可用 `pip install --upgrade webstone` 更新。要固定版本或试用 GitHub `main` 分支上尚未发布的代码，见[安装选项](dependencies.md#install-webstone)。

打开终端打印的报告路径。示例包含一个预期通过和一个预期失败，无需浏览器、Docker 或 API 密钥。

接下来可以[用 HTTP、Moli 或 Chromium 读取本地文章](../examples/web_fetch/README.md)。各 Track 指南列出了适配器、凭据和在线评测命令。

### 命令

用 `webstone tracks` 列出评测，运行 `webstone <track> --help` 查看支持的命令。默认运行 Web Fetch。

- **生成报告**　`run` 采集数据，`score` 可用已有证据重新评分。工作流在启动 `report` 前核对已记录的输入文件哈希。
- **发布报告**　先用 `check` 检查成品，再用 `package` 打包、`publish` 发布。

[命令与产物](spec.md#command-surface) · [提交并核对榜单结果](agent-workflows.md#submit-and-verify-a-workflow-result)

## 评测流程

按任务选择评测流程，各指南提供任务约定、环境配置和可运行示例。

| 流程 | 对应评测集与任务集 | 使用指南 |
| --- | --- | --- |
| Web Fetch | [LexBench-Web-Fetch](https://huggingface.co/datasets/Lexmount/LexBench-Web-Fetch)、[LexBench-WebMainBench](https://huggingface.co/datasets/Lexmount/LexBench-WebMainBench)、[LexBench-WCXB](https://huggingface.co/datasets/Lexmount/LexBench-WCXB) | [本地示例](../examples/web_fetch/README.md) · [完整指南](../src/harness/web_fetch/README.md) |
| Web Search | [LexBench-Web-Search](https://huggingface.co/datasets/Lexmount/LexBench-Web-Search)：场景问题，以及 [LexBench-SimpleQA-Verified](https://huggingface.co/datasets/Lexmount/LexBench-SimpleQA-Verified) 检索任务 | [本地示例](../examples/web_search/README.md) · [完整指南](../src/harness/web_search/README.md) |
| Web Extract | [LexBench-Web-Extract](https://huggingface.co/datasets/Lexmount/LexBench-Web-Extract)：按页面编写提取问题；[Zyte Product Extraction](https://huggingface.co/datasets/Lexmount/LexBench-Zyte-Product-Extraction)：140 个商品页；[SWDE](../examples/web_extract/README.md#swde-multi-domain-extraction)：80 个站点、800 页；[Expanded SWDE](https://huggingface.co/datasets/Lexmount/LexBench-Expanded-SWDE)、[NewsXLM](https://huggingface.co/datasets/Lexmount/LexBench-NewsXLM) 和 [LiveWeb-IE](https://huggingface.co/datasets/Lexmount/LexBench-LiveWeb-IE)：分别管理版本，支持公网快照或原站实时字段提取 | [网页结构化字段提取](../examples/web_extract/README.md) |
| Browser Trajectory Replay | [LexBench-Headless-Browser](https://huggingface.co/datasets/Lexmount/LexBench-Headless-Browser) 固定场景、[自建固定动作任务](https://huggingface.co/datasets/Lexmount/LexBench-Trajectory-Replay)使用显式断言；[WebArena Replay](https://huggingface.co/datasets/Lexmount/LexBench-WebArena-Replay)使用官方评测器 | [Headless 输入与上游运行器](https://huggingface.co/datasets/Lexmount/LexBench-Headless-Browser#execute-with-the-original-runner) · [自建任务集](../examples/trajectory_replay/README.md) · [WebArena Replay](../examples/trajectory_replay/public_webarena/README.md) |

可使用这些评测集，也可[接入自己的任务](benchmarks.md)。新的浏览器和工具通过已有[适配接口](provider-contract.md)接入。

Web Extract 也支持[网页专属 query 目录](../examples/web_extract/README.md#page-specific-query-catalogs)：
每页保存 URL、主要内容区域、来源特点及多个独立问题，输入始终为 `url + query + schema`。
使用 `prepare --benchmark queries --unit query|page` 选择逐问题请求或同页组合请求；
`--draft` 只导出草案，不能进入正式采集。验收使用明确的 JSON 答案及程序规则，分别统计问题和网页表现。
文章问题围绕正文，动态问题需要目标记录的原始页面与渲染证据；完整格式和当前支持范围见上述指南。

实验性的 [Browser Use](../examples/browser_use/README.md) 则把任务交给 Agent，由它自行决定浏览器动作，再由任务评测器检查执行结果。它包含模型和规划带来的波动，因此单独评测。

<details>
<summary>展开各类评测的流程图</summary>

### Web Fetch

使用 `--providers configured --provider-config configs/providers.example.json` 选择可复用的十种 Web Fetch 方法；默认每次调用 30 秒，失败允许重试一次。详见[适配器规则](provider-contract.md#selected-native-cohort)。

```mermaid
flowchart LR
    A["冻结 HTML 或 URL<br/>及参考证据"]:::input --> B["直接调用<br/>工具或浏览器"]:::run
    B --> C["保存响应、文件<br/>和执行指标"]:::evidence
    C --> D["程序检查任务要求<br/>计算内容指标"]:::score
    classDef input fill:#eff6ff,stroke:#60a5fa,color:#1e3a8a
    classDef run fill:#f5f3ff,stroke:#a78bfa,color:#4c1d95
    classDef evidence fill:#f0fdf4,stroke:#4ade80,color:#14532d
    classDef score fill:#fffbeb,stroke:#fbbf24,color:#78350f
```

### Web Search

```mermaid
flowchart LR
    A["固定问题、来源要求<br/>和评分标准"]:::input --> B["直接调用搜索工具<br/>保存原始排名<br/>响应和执行证据"]:::run
    B --> D["程序检查检索结果<br/>与来源要求"]:::score
    B -. 需要分级时 .-> E["相关性分级<br/>人工或明确选用的模型"]:::score
    D --> F["由程序汇总<br/>评测指标"]:::score
    E --> F
    classDef input fill:#eff6ff,stroke:#60a5fa,color:#1e3a8a
    classDef run fill:#f5f3ff,stroke:#a78bfa,color:#4c1d95
    classDef evidence fill:#f0fdf4,stroke:#4ade80,color:#14532d
    classDef score fill:#fffbeb,stroke:#fbbf24,color:#78350f
```

相关性分级属于评分环节；按需复核则检查评分结果及其证据。

### Browser Trajectory Replay

#### Headless 场景与对比报告

Headless 通过在本地测试页面上回放固定场景，检查浏览器和驱动的兼容性。已有对比的任务执行与评分由上游运行器负责，Webstone 读取结果生成报告。原版 benchmark 还包含单项 CDP 和 Web 平台探针，并非每个任务都是多步轨迹。

```mermaid
flowchart LR
    A["本地测试页面<br/>固定场景与驱动配置"]:::input --> B["通过上游驱动<br/>回放固定动作"]:::run
    B --> C["保存响应与测量数据"]:::evidence
    C --> D["任务内置检查<br/>记录兼容性结果"]:::score
    classDef input fill:#eff6ff,stroke:#60a5fa,color:#1e3a8a
    classDef run fill:#f5f3ff,stroke:#a78bfa,color:#4c1d95
    classDef evidence fill:#f0fdf4,stroke:#4ade80,color:#14532d
    classDef score fill:#fffbeb,stroke:#fbbf24,color:#78350f
```

#### WebArena

```mermaid
flowchart LR
    A["自建站点<br/>准备约定的初始状态"]:::input --> C["用 Playwright<br/>重放同一组固定动作"]:::run
    B["已验证的人工录制轨迹<br/>及冻结的任务版本"]:::input --> C
    C --> D["保存响应、页面观察<br/>和网络记录"]:::evidence
    D --> E["WebArena-Verified<br/>固定版本的程序评测器"]:::score
    classDef input fill:#eff6ff,stroke:#60a5fa,color:#1e3a8a
    classDef run fill:#f5f3ff,stroke:#a78bfa,color:#4c1d95
    classDef evidence fill:#f0fdf4,stroke:#4ade80,color:#14532d
    classDef score fill:#fffbeb,stroke:#fbbf24,color:#78350f
```

任务完成情况由程序验收，不使用 LLM judge。

#### 仓库自建任务

```mermaid
flowchart LR
    A["固定任务、轨迹<br/>和预期输出"]:::input --> B["在对应页面上<br/>重放同一组动作"]:::run
    B --> C["保存输出<br/>和执行指标"]:::evidence
    C --> D["程序断言检查输出<br/>汇总性能指标"]:::score
    classDef input fill:#eff6ff,stroke:#60a5fa,color:#1e3a8a
    classDef run fill:#f5f3ff,stroke:#a78bfa,color:#4c1d95
    classDef evidence fill:#f0fdf4,stroke:#4ade80,color:#14532d
    classDef score fill:#fffbeb,stroke:#fbbf24,color:#78350f
```

</details>

## 设计原则

我们希望评测结果稳定复现、过程可控、结论可信赖。为此，遵循以下三个原则。

1. **尽可能使用确定的答案，尽可能程序化评分，尽可能不依赖 LLM as a judge**

    有明确答案和验收条件的任务，尽可能用程序判断结果，减少模型判断带来的波动。但这不是完全排除 LLM as a judge：Web Search 的相关性分级就适合使用模型，前提是明确评分标准，并保留评分依据与结果。

2. **直接调用被测工具，回放预先确定的动作**

    Web Fetch、Web Search 直接调用被测工具；Browser Trajectory Replay 执行预先确定的动作，可用于检查浏览器兼容性或验证网站任务是否完成。让各个参与方按同样的任务约定执行，去掉额外的 LLM 决策和 Agent 规划这两个波动来源，并保留任务输入、代码版本和执行配置。

3. **方便审查，可校验**

    用 LLM as a verifier 对程序判定及其依据多做一层校验，按需触发，默认不运行。生成本地 HTML 报告，支持从汇总指标下钻到每一个结果，查看原始响应、操作轨迹、日志和评分依据。100% 人工审查成本高，因此也要方便人工抽样审查。

评分与复核的详细要求见[评测设计](benchmarks.md#evaluation-design)。

## 报告

结果和证据默认保存在本地 `~/.webstone/runs/`，也可用 `--output ./fixture-run` 指定新目录。HTML 报告包含结果对比、逐题结果、完整响应和失败证据。本地评测、评分和查看 HTML 无需 Yours 账号或发布授权。

快速开始里的 Web Fetch 流程默认在 `run` 后生成本地报告。加 `--no-report` 可只保存结果；`score --no-report` 只重算评分，不重建 HTML。用新目录保存结果，之后可以从已有证据生成或重建报告，无需重复调用：

```sh
webstone run --delay 0 --no-report --output ./fixture-run
webstone report ./fixture-run
```

上面的示例默认生成英文，加 `--language zh` 可选中文。重建时不指定语言，会沿用已保存的语言。其他报告格式见[报告语言说明](report-hosting.md#report-languages)。

### 按需分享

明确要求分享并授权发布后，打开 Yours（[全球站 .com](https://yours.lexmount.com/artifact-site) · [中国站 .cn](https://yours.lexmount.cn/artifact-site)），安装网站提供的 skill，按引导发布本地报告并设置访问权限。上传是独立操作，生成本地报告不会自动发布。

评分代码随 Webstone 安装；数据集提交和文件哈希由[数据锁文件](../src/harness/benchmarks/data-lock.json)指定。报告记录 Webstone 构建版本和选定的评测版本。结果比较规则见[版本说明](benchmarks.md#benchmark-editions)，历史数据见[参考输入](reference-inputs.md)，本地构建与正式发布要求见[报告指南](report-hosting.md)。

<details>
<summary>展开报告下钻、重建与分享流程</summary>

```mermaid
flowchart LR
    A["保存的结果<br/>与原始证据"]:::evidence -->|按需构建或重建| B["本地 HTML 报告"]:::run
    B --> C["下钻到每一个结果<br/>查看响应、动作和日志"]:::evidence
    B -. 明确请求并授权 .-> D["通过 Yours<br/>分享报告"]:::evidence
    A -. 仅按需触发 .-> V["LLM verifier"]:::score
    V -. 复核发现 .-> B
    classDef input fill:#eff6ff,stroke:#60a5fa,color:#1e3a8a
    classDef run fill:#f5f3ff,stroke:#a78bfa,color:#4c1d95
    classDef evidence fill:#f0fdf4,stroke:#4ade80,color:#14532d
    classDef score fill:#fffbeb,stroke:#fbbf24,color:#78350f
```

复核补充审查发现，不自动改写分数。

</details>

## 提交评测结果

新方法首次上榜，请先按[接入指南](../CONTRIBUTING.md#add-a-method)在 Webstone 提交可运行的配置或适配器。维护者会统一评测并发布首份成绩。已经上榜的方法可以[直接提交新成绩和公开证据](https://github.com/lexmount/webstone-site/blob/main/README.md#for-agents)。

## 数据集与代码

首次引用写 **LexBench-Web-Fetch（LB-WF）**，后续正文、表格和图中可直接用 **LB-WF**。`LB` 代表 LexBench。引用评测结果时附上数据集链接和版本；引用第三方来源时保留上游原名。

<details>
<summary>Hugging Face 数据集</summary>

这些数据集用于 Webstone 的评测，提供版本化题目、验收要求和参考输入。

| 数据集全名 | 简称 | 用途 |
| --- | --- | --- |
| [LexBench-Web-Fetch](https://huggingface.co/datasets/Lexmount/LexBench-Web-Fetch) | **LB-WF** | Web Fetch 题目、验收要求和参考输入绑定 |
| [LexBench-Web-Search](https://huggingface.co/datasets/Lexmount/LexBench-Web-Search) | **LB-WS** | 搜索场景问题和来源要求；事实问答由 SimpleQA Verified 提供 |
| [LexBench-WebMainBench](https://huggingface.co/datasets/Lexmount/LexBench-WebMainBench) | **LB-WMB** | 修正参考答案后的 WebMainBench 任务及修订依据 |
| [LexBench-SimpleQA-Verified](https://huggingface.co/datasets/Lexmount/LexBench-SimpleQA-Verified) | **LB-SQAV** | 按输入长度筛选的 SimpleQA Verified 检索任务，保留原始答案 |
| [LexBench-WCXB](https://huggingface.co/datasets/Lexmount/LexBench-WCXB) | **LB-WCXB** | 已核验来源的冻结提取输入和参考答案 |
| [LexBench-Headless-Browser](https://huggingface.co/datasets/Lexmount/LexBench-Headless-Browser) | **LB-HB** | CDP、自动化驱动和 Web 平台的可执行任务；场景设计规格保留在原始文件中 |
| [LexBench-Trajectory-Replay](https://huggingface.co/datasets/Lexmount/LexBench-Trajectory-Replay) | **LB-TR** | Webstone 自建的 30 个公网任务，包含固定动作和确定性验收条件 |
| [LexBench-WebArena-Replay](https://huggingface.co/datasets/Lexmount/LexBench-WebArena-Replay) | **LB-WAR** | 官方完整任务集；较小规模的 Browser Trajectory Replay 版本保留为版本化原始输入 |
| [LexBench-Zyte-Product-Extraction](https://huggingface.co/datasets/Lexmount/LexBench-Zyte-Product-Extraction) | **LB-ZPE** | 冻结商品网页及价格、SKU、库存参考答案 |
| [LexBench-SWDE](https://huggingface.co/datasets/Lexmount/LexBench-SWDE) | **LB-SWDE** | SWDE 多领域冻结网页字段提取 |
| [LexBench-Expanded-SWDE](https://huggingface.co/datasets/Lexmount/LexBench-Expanded-SWDE) | **LB-ESWDE** | Expanded SWDE 字段提取样本 |
| [LexBench-NewsXLM](https://huggingface.co/datasets/Lexmount/LexBench-NewsXLM) | **LB-NXLM** | 多语言新闻网页字段提取 |
| [LexBench-LiveWeb-IE](https://huggingface.co/datasets/Lexmount/LexBench-LiveWeb-IE) | **LB-LWIE** | 实时网站的记录与列表提取 |

这 30 个公网轨迹任务由 Webstone 自建，部分交互设计借鉴了 Headless 的场景规格，没有导入 Headless 或 WebArena 的完整任务。任务文件固定了动作和预期输出，线上网页仍可能变化。

</details>

<details>
<summary>评测代码与上游来源</summary>

Web Fetch 和 Web Search 的评分代码分别位于本仓库的 [src/lexbench_webfetch/](../src/lexbench_webfetch/) 和 [src/lexbench_websearch/](../src/lexbench_websearch/)，安装和运行见上文快速开始。

| 组件 | 用途 | 代码或来源 |
| --- | --- | --- |
| Headless Browser | 原始 CDP、驱动和本地测试站点的运行程序 | [原仓库](https://github.com/lexmount/Lexbench-Headless-Browser) |
| WebMainBench | 固定版本的提取评分器及上游署名 | [维护分支](https://github.com/lexmount/WebMainBench/tree/lex-main) · [上游](https://github.com/opendatalab/WebMainBench) |
| WebArena-Verified | 重放和实验性 Agent 集成使用的官方评测器 | [维护分支](https://github.com/lexmount/webarena-verified/tree/lex-main) · [上游](https://github.com/ServiceNow/webarena-verified) |
| WCXB | HF 核验版本的原始数据来源 | [上游](https://github.com/Murrough-Foley/web-content-extraction-benchmark) |

Playwright、提取库和配套运行环境的固定版本见[依赖说明](dependencies.md)，引用要求和数据权利见[第三方说明](../THIRD_PARTY.md)。引用 Webstone 时，也请引用实际使用的评测集与上游数据。

</details>

<details>
<summary>浏览器与工具</summary>

| 项目 | 类型 | 用途 |
| --- | --- | --- |
| [Moli](https://github.com/lexmount/moli) | 浏览器 | 按相同任务规则参与评测 |
| [WebFetch CLI](https://github.com/lexmount/webfetch-cli) | 命令行客户端 | 调用 Lexmount WebFetch 服务 |
| [CowAgent](https://github.com/zhayujie/CowAgent) | Agent 框架 | Web Fetch 工具基线和实验性 Agent 集成 |
| [OpenClaw](https://github.com/openclaw/openclaw) | Agent 框架 | Web Fetch 工具基线和实验性 Agent 集成 |
| [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) | Agent 框架 | Web Fetch 工具基线和实验性 Agent 集成 |

</details>

## 版本

已发布版本、变更和依赖见[发布记录](https://github.com/lexmount/webstone/releases)。升版规则与报告版本绑定见[版本说明](releases.md)。

## 参与贡献

代码归属、测试和 PR 规范见 [CONTRIBUTING](../CONTRIBUTING.md)。反馈问题请[提交可复现的示例](https://github.com/lexmount/webstone/issues)。

```sh
make setup-test
make ci
```

[仓库规范](spec.md) · [代码结构](architecture.md) · [安全](../SECURITY.md) · [第三方内容](../THIRD_PARTY.md) · [Apache 2.0](../LICENSE)


## Community

[26 条记录](https://webstone.lexmount.io/#community) · 项目与 Star 截至 2026-12-31 · [调研提示词](community-research.md)

<details>
<summary><strong>评测 (5)</strong> · <a href="https://github.com/hupe1980/pageon/commit/90c0c159d7f735238fef82ea24cea6e8d72eec3b">pageon</a>、<a href="https://github.com/lexmount/webstone/pull/579#measurement-report">EveryInfra</a>、<a href="https://github.com/lexmount/webstone/pull/576#measurement-report">TinyFish</a>、<a href="https://webfold.ai/benchmarks/browser-compatibility/">Webfold</a>、<a href="https://github.com/lexmount/webstone/pull/560">Clearcote</a></summary>

| 项目与出处 | 类型 | 用途 |
| --- | --- | --- |
| [pageon](https://github.com/hupe1980/pageon/commit/90c0c159d7f735238fef82ea24cea6e8d72eec3b) [★ 1](https://github.com/hupe1980/pageon) | 浏览器引擎 | 用同一评分器对比 pageon 与 Chromium。 |
| [EveryInfra](https://github.com/lexmount/webstone/pull/579#measurement-report) | 网页接口 | 搜索有效结果 540/745，读取达标 102/530。 [#568](https://github.com/lexmount/webstone/issues/568) |
| [TinyFish](https://github.com/lexmount/webstone/pull/576#measurement-report) | 网页接口 | TinySearch 有效结果 610/745，命中标注来源 558/831。 [#569](https://github.com/lexmount/webstone/issues/569) |
| [Webfold](https://webfold.ai/benchmarks/browser-compatibility/) [★ 2](https://github.com/webfold-ai/webfold) | 浏览器引擎 | 兼容性通过 1,925/1,928，Chrome 全部通过。 |
| [Clearcote](https://github.com/lexmount/webstone/pull/560) [★ 339](https://github.com/clearcotelabs/clearcote-browser) | 浏览器引擎 | 回放试跑与 Chromium 持平，本地 25/30，容器 27/30。 [#570](https://github.com/lexmount/webstone/issues/570) |

</details>

<details>
<summary><strong>产品改进 (2)</strong> · <a href="https://github.com/lightpanda-io/browser/pull/5364">Lightpanda</a>、<a href="https://github.com/can1357/oh-my-pi/commit/4ff706c0e8be1d9c7349fca9f66944db3f98910b">oh-my-pi</a></summary>

| 项目与出处 | 类型 | 用途 |
| --- | --- | --- |
| [Lightpanda](https://github.com/lightpanda-io/browser/pull/5364) [★ 44,130](https://github.com/lightpanda-io/browser) | 浏览器引擎 | 修复 Markdown 和语义树漏读 iframe 的问题。 |
| [oh-my-pi](https://github.com/can1357/oh-my-pi/commit/4ff706c0e8be1d9c7349fca9f66944db3f98910b) [★ 42,280](https://github.com/can1357/oh-my-pi) | 编程智能体 | 改为默认读取整页，30 页中达标数从 8 增至 18。 |

</details>

<details>
<summary><strong>集成复用 (4)</strong> · <a href="https://github.com/ratneshdagli/All-Crawl-System/blob/5e3313251a71cad242572a005dd98700f1156171/benchmarks/lexbench_score.py">All-Crawl-System</a>、<a href="https://github.com/sudosubin/agents.nix/pull/309333">agents.nix</a>、<a href="https://github.com/lexmount/livestage/blob/main/README.md">LiveStage</a>、<a href="https://github.com/luotiandong799-coder/AI-Skills/blob/64b3015ab0bfd4730362c5847989683ae72f8c47/research/web-scrape/SKILL.md">AI-Skills</a></summary>

| 项目与出处 | 类型 | 用途 |
| --- | --- | --- |
| [All-Crawl-System](https://github.com/ratneshdagli/All-Crawl-System/blob/5e3313251a71cad242572a005dd98700f1156171/benchmarks/lexbench_score.py) [★ 0](https://github.com/ratneshdagli/All-Crawl-System) | 网页工具库 | 用评分器核对已保存网页的正文。 |
| [agents.nix](https://github.com/sudosubin/agents.nix/pull/309333) [★ 26](https://github.com/sudosubin/agents.nix) | 软件包管理 | 将 Nix 版 Webstone 技能从 0.12.0 升至 0.13.0。 |
| [LiveStage](https://github.com/lexmount/livestage/blob/main/README.md) [★ 10](https://github.com/lexmount/livestage) | 评测框架 | 复用调度器和报告模板评测桌面智能体。 |
| [AI-Skills](https://github.com/luotiandong799-coder/AI-Skills/blob/64b3015ab0bfd4730362c5847989683ae72f8c47/research/web-scrape/SKILL.md) [★ 1](https://github.com/luotiandong799-coder/AI-Skills) | 智能体技能 | 分开检查访问、页面有效性与内容完整性。 |

</details>

<details>
<summary><strong>社区贡献 (5)</strong> · <a href="https://github.com/lexmount/webstone/pull/494">Moli</a>、<a href="https://github.com/lexmount/webstone/pull/537">Diting</a>、<a href="https://github.com/lexmount/webstone/pull/473">MrScraper</a>、<a href="https://github.com/lexmount/webstone/pull/559">TristanIsK</a>、<a href="https://github.com/lexmount/webstone/pull/538">DX39062</a></summary>

| 项目与出处 | 类型 | 用途 |
| --- | --- | --- |
| [Moli](https://github.com/lexmount/webstone/pull/494) [★ 25,753](https://github.com/lexmount/moli) | 浏览器引擎 | 为 Moli 1.1.31 提交 8 套 Web Fetch 配置。 |
| [Diting](https://github.com/lexmount/webstone/pull/537) [★ 31](https://github.com/yinnho/diting) | 浏览器引擎 | 接入自托管搜索，提议对比正文与整页抓取。 [#571](https://github.com/lexmount/webstone/issues/571) |
| [MrScraper](https://github.com/lexmount/webstone/pull/473) | 网页接口 | 接入 JSON 提取，申请 Zyte 和 SWDE 评测。 [#567](https://github.com/lexmount/webstone/issues/567) |
| [TristanIsK](https://github.com/lexmount/webstone/pull/559) | 贡献者 | 支持实验分支复用评测镜像。 |
| [DX39062](https://github.com/lexmount/webstone/pull/538) | 贡献者 | 修复回放等待文字时提前超时的问题。 |

</details>

<details>
<summary><strong>报道与引用 (10)</strong> · <a href="https://theprimary.com/ai-tech/2026-12-28/web-requests-returning-success-codes-often-deliver-empty-pages-to-automated-agents#arthist">The Primary</a>、<a href="https://dataphoenix.info/news/lexbench-web-fetch-moli-chromium-browser-tests">Data Phoenix</a>、<a href="https://www.agents-report.net/lexbench-web-fetch-agent-browser-benchmark/">Agents Report</a>、<a href="https://aixai.ru/blog/lexbench-web-fetch/">aixai.ru</a>、<a href="https://github.com/brianlzhou/benchmark-almanac/pull/1005">Benchmark Almanac</a>、<a href="https://www.scrapingbee.com/blog/moli-headless-browser/">ScrapingBee</a>、<a href="https://github.com/OSU-NLP-Group/GUI-Agents-Paper-List/blob/ce485551a215a1590076b8b3b83b3173f04e9eaf/adjacent.yaml">OSU NLP</a>、<a href="https://github.com/FrontierMiningAI/ai-benchmarks/commit/68f9efc63e0cde9d6c453fa868613ee30e934103">FrontierMiningAI</a>、<a href="https://github.com/jgoldfoot/BiModalDesign/pull/207">BiModalDesign</a>、<a href="https://akillness.github.io/posts/moli-benchmark-provenance-audit/">Fodev JEO</a></summary>

| 项目与出处 | 类型 | 用途 |
| --- | --- | --- |
| [The Primary](https://theprimary.com/ai-tech/2026-12-28/web-requests-returning-success-codes-often-deliver-empty-pages-to-automated-agents#arthist) | 新闻媒体 | 结合 532 个任务解释 HTTP 200 下的正文缺失。 |
| [Data Phoenix](https://dataphoenix.info/news/lexbench-web-fetch-moli-chromium-browser-tests) | 新闻媒体 | 报道请求成功率相同、达标数却相差 90 项的结果。 |
| [Agents Report](https://www.agents-report.net/lexbench-web-fetch-agent-browser-benchmark/) | 技术博客 | 解读 Web Fetch 八类任务。 |
| [aixai.ru](https://aixai.ru/blog/lexbench-web-fetch/) | 技术博客 | 介绍智能体网页内容验收方法。 |
| [Benchmark Almanac](https://github.com/brianlzhou/benchmark-almanac/pull/1005) [★ 13](https://github.com/brianlzhou/benchmark-almanac) | 评测目录 | 汇编成绩，区分重新评分和重新运行。 |
| [ScrapingBee](https://www.scrapingbee.com/blog/moli-headless-browser/) | 技术博客 | 在浏览器迁移指南中引用 LexBench。 |
| [OSU NLP](https://github.com/OSU-NLP-Group/GUI-Agents-Paper-List/blob/ce485551a215a1590076b8b3b83b3173f04e9eaf/adjacent.yaml) [★ 947](https://github.com/OSU-NLP-Group/GUI-Agents-Paper-List) | 研究目录 | 在 GUI 智能体研究目录收录论文和数据集。 |
| [FrontierMiningAI](https://github.com/FrontierMiningAI/ai-benchmarks/commit/68f9efc63e0cde9d6c453fa868613ee30e934103) [★ 0](https://github.com/FrontierMiningAI/ai-benchmarks) | 评测目录 | 收录 Web Fetch 和对应数据集。 |
| [BiModalDesign](https://github.com/jgoldfoot/BiModalDesign/pull/207) [★ 2](https://github.com/jgoldfoot/BiModalDesign) | 研究周报 | 在周报中讨论请求成功与内容可用的差异。 |
| [Fodev JEO](https://akillness.github.io/posts/moli-benchmark-provenance-audit/) | 技术博客 | 核对兼容性与资源数据的不同测试来源。 |

</details>

## 引用 Webstone

使用 LexBench-Web-Fetch 时，请引用[评测论文](https://arxiv.org/abs/2612.28703)。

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
