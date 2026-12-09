"""Publish a diagnostic view of complete live Web Extract query measurements."""

from collections import Counter
from html import escape, unescape
from pathlib import Path

from bs4 import BeautifulSoup

from harness.reporting.links import check as check_links
from harness.reporting.presentation import check_presentation
from harness.reporting.release_check import check_report_identity
from harness.web_extract import report
from harness.web_extract.dataset import benchmark_config, case_input_relative
from harness.web_extract.pipeline import digest, read_json, save_json, validate_dataset

MODE = "query-diagnostic"
DATA = "data/query-results.json"
STYLE = Path(__file__).parent / "assets/query-leaderboard.css"
SIDEBAR = (
    '<aside class="query-sidebar" aria-label="Webstone">'
    '<a class="query-brand" href="https://webstone.lexmount.io/">Webstone</a>'
    '<p>Web Tools</p><a class="query-track" href="index.html">Web Extract</a>'
    '<a class="query-leaderboard" '
    'href="https://webstone.lexmount.io/?track=webextract">官方总榜 ↗</a>'
    "</aside>"
)
NOTICE = {
    "en": "Live diagnostic · frozen references · machine scoring",
    "zh": "线上诊断实测 · 冻结参考答案 · 机器评分",
}
PRIMARY_ROUTES = ("index", "results", "dataset", "protocol", "interpretation", "review")


def page_label(route):
    return "审计与修正" if route == "review" else report.page_label(route, "zh")


def selected_content(profile, content=None):
    instance = read_json(profile)
    binding = instance["research_report"]["content"]
    relative = Path(binding["path"])
    path = profile.parent / relative
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or path.is_symlink()
        or digest(path.read_bytes()) != binding["sha256"]
        or (content is not None and content.resolve() != path.resolve())
    ):
        raise ValueError("Query report content differs from the selected profile")
    if instance.get("independent_result_review_scope") not in (None, "none"):
        raise ValueError("The query diagnostic has no independent result review")
    return read_json(path), path


def verified_matrix(home, profile, model):
    """Use the same source and scoring verification that feeds the total board."""
    dataset = validate_dataset(home, profile)
    if (
        dataset.get("input_mode") != "live"
        or benchmark_config(home)["benchmark"].reference_format != "json"
    ):
        raise ValueError("The query diagnostic requires live JSON queries")
    manifest = home / "dataset/manifest.json"
    source_manifest = Path(model["dataset_manifest"])
    if source_manifest.is_symlink() or digest(source_manifest.read_bytes()) != digest(
        manifest.read_bytes()
    ):
        raise ValueError("Query report dataset binding differs")
    truth = read_json(home / "dataset/dataset/ground-truth.json")
    cases = {
        cid: {"page_id": value["task"]["page_id"], "query_id": value["task"]["queries"][0]["id"]}
        for cid, value in truth.items()
    }
    if any(len(value["task"]["queries"]) != 1 for value in truth.values()):
        raise ValueError("Query report requires one query per case")
    methods = {}
    for selection in model["evidence_runs"]:
        source = report.resolve_run_path(home, selection["run"])
        contract, rows, receipt = report.cohort_source(source, selection, home, truth)
        method = contract["methods"][0]
        if method in methods or not receipt.get("measurement_sha256") or receipt["certified"]:
            raise ValueError("Query report requires distinct, complete live measurements")
        scores = receipt["scores"][method]
        verdicts = {item["id"]: item for item in scores["requests"]}
        if set(verdicts) != set(truth):
            raise ValueError("Query scoring does not cover the bound population")
        results = {}
        for row in rows:
            cid = row["case_id"]
            if (
                row["input_sha256"]
                != dataset["files"][case_input_relative(cid, truth[cid])]["sha256"]
            ):
                raise ValueError("Query request binding differs from the measured call")
            results[cid] = {
                "accepted": verdicts[cid]["accepted"],
                "schema_valid": verdicts[cid]["schema_valid"],
                "http_status": row.get("http_status"),
                "elapsed_seconds": row.get("elapsed_seconds"),
                "structured": row.get("compatibility") == "structured_output",
                "failure_stage": report.failure_stage(row),
            }
        methods[method] = {
            "results": results,
            "page_all_correct": scores["page_all_correct"],
            "plan_sha256": selection["plan_sha256"],
            "measurement_sha256": receipt["measurement_sha256"],
            "execution_policy": contract["execution_policy"],
            "physical_calls": sum(len(row.get("physical_attempts", [row])) for row in rows),
            "retry_seconds": sum(row.get("retry_execution_seconds", 0) for row in rows),
        }
        if receipt.get("assessment"):
            original = read_json(source / "scores.json")["scores"][method]
            original_verdicts = {item["id"]: item["accepted"] for item in original["requests"]}
            methods[method]["revision"] = {
                "assessment_sha256": receipt["assessment"]["sha256"],
                "previous_accepted": sum(original_verdicts.values()),
                "changed_cases": [
                    cid for cid in truth if original_verdicts[cid] != results[cid]["accepted"]
                ],
            }
    if not methods or set(methods) != set(model["participants"]):
        raise ValueError("Query report must bind every declared method exactly once")
    return {"cases": cases, "methods": methods}


def metric_table(matrix, labels):
    records = []
    total = len(matrix["cases"])
    for method, value in matrix["methods"].items():
        results = value["results"].values()
        accepted = sum(row["accepted"] for row in results)
        pages = value["page_all_correct"]
        records.append(
            (
                accepted,
                [
                    escape(labels[method]),
                    f"{accepted} / {total}",
                    f"{accepted / total:.2%}",
                    str(sum(row["structured"] for row in results)),
                    f"{pages['accepted']} / {pages['total']}",
                    str(sum(row["http_status"] is None for row in results)),
                ],
            )
        )
    records.sort(key=lambda item: (-item[0], unescape(item[1][0]).strip()))
    return report.record_comparison(
        [
            "方法",
            "正确 / 全部",
            "查询准确率 ↑",
            "采集时识别的结构化回包",
            "全对网页 / 全部",
            "无 HTTP 回应",
        ],
        [row for _, row in records],
        {2: ("query-accuracy", "max", [n / total for n, _ in records])},
        pin_method=True,
        rank_column=2,
    )


def timing_rows(matrix):
    return [
        {"method": method, "elapsed_seconds": row["elapsed_seconds"]}
        for method, measurements in matrix["methods"].items()
        for row in measurements["results"].values()
    ]


def timing_table(matrix, labels, prices):
    return report.operating_metrics(
        list(labels),
        timing_rows(matrix),
        prices,
        "zh",
        labels,
        compared=(),
    )


def revision_table(matrix, labels):
    total = len(matrix["cases"])
    rows = []
    for method, value in matrix["methods"].items():
        if "revision" not in value:
            continue
        revision = value["revision"]
        before = revision["previous_accepted"]
        after = sum(row["accepted"] for row in value["results"].values())
        rows.append(
            [
                escape(labels[method]),
                f"{before} / {total} ({before / total:.2%})",
                f"{after} / {total} ({after / total:.2%})",
                "、".join(f"<code>{escape(cid)}</code>" for cid in revision["changed_cases"])
                or "无",
            ]
        )
    if not rows:
        return ""
    return "<h2>评分修正</h2>" + report.table(
        ["方法", "原评分", "修正后", "判定变化的案例"], rows, attrs="data-query-revision"
    )


def assemble(output, content, *, home, run, language, profile):
    report.require_external_output(output)
    if language != "zh" or (output.exists() and any(output.iterdir())):
        raise ValueError("The query diagnostic needs an empty output directory and Chinese edition")
    model, content = selected_content(profile, content)
    matrix = verified_matrix(home, profile, model)
    labels = {m: item["label"] for m, item in model["participants"].items()}
    output.mkdir(parents=True, exist_ok=True)
    (output / "style.css").write_text(
        report.CSS + "\n" + STYLE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (output / "app.js").write_text(report.JS, encoding="utf-8")
    report.copy_report_assets(output, content, model)
    profile_view = report.copy_input_profile(output, profile)
    save_json(output / DATA, matrix)
    navigation = [
        {"route": route, "label": page_label(route), "primary": route in PRIMARY_ROUTES}
        for route in (
            *PRIMARY_ROUTES,
            *(route for route in report.PAGES if route not in PRIMARY_ROUTES),
        )
    ]
    return report.ExtractEvidence(
        output=output,
        mode=MODE,
        model=model,
        content=content,
        profile=profile,
        home=home,
        language=language,
        languages=(language,),
        methods=list(labels),
        labels=labels,
        truth=matrix["cases"],
        rows=[],
        prices=model["prices"],
        audit=None,
        completion=None,
        input_profile=profile_view,
        public_receipts=[profile_view],
        observations=len(matrix["cases"]) * len(labels),
        planned_methods=list(labels),
        title=model["title"],
        details=matrix,
        page_options={"notice": NOTICE[language], "sidebar": SIDEBAR, "navigation": navigation},
    )


def result_cell(result):
    verdict = "正确" if result["accepted"] else "未通过"
    http = result["http_status"] or "无回应"
    seconds = result["elapsed_seconds"]
    timer = f"{seconds:.2f} 秒" if seconds is not None else "—"
    stage = result["failure_stage"] if not result["accepted"] else ""
    return f"{verdict} · {http} · {timer}" + (f" · {escape(stage)}" if stage else "")


def result_table(matrix, labels):
    return report.table(
        ["案例 ID", "查询", *map(escape, labels.values())],
        [[f"<code>{escape(cid)}</code>", escape(case["query_id"]),
          *(result_cell(matrix["methods"][method]["results"][cid]) for method in labels)]
         for cid, case in matrix["cases"].items()],
        inventory=True,
        attrs="data-query-inventory data-sortable",
    )


def pages(evidence, language, write):
    matrix, labels, model = evidence.details, evidence.labels, evidence.model
    methods = matrix["methods"]
    comparison = metric_table(matrix, labels)
    cases = matrix["cases"]

    bodies = {
        "index": "<section data-core-metrics>"
        + comparison
        + "</section>"
        + "<p>准确率越高越好。耗时以秒计，包含失败请求，越低越好。"
        "同一网页的查询全部通过才计为全对网页。</p>"
        + timing_table(matrix, labels, evidence.prices),
        "dataset": f"<p>{len(cases)} 条查询，覆盖 "
        f"{len({value['page_id'] for value in cases.values()})} 个原始网页。</p>"
        '<p><a href="../data/query-results.json">下载逐条机器评分和耗时</a></p>',
        "results": result_table(matrix, labels),
        "protocol": report.table(
            ["方法", "并发", "实际调用", "恢复重试耗时（秒）"],
            [
                [
                    escape(labels[m]),
                    item["execution_policy"]["max_in_flight"],
                    item["physical_calls"],
                    f"{item['retry_seconds']:.3f}",
                ]
                for m, item in methods.items()
            ],
        ),
        "candidates": "<ul>"
        + "".join(f"<li>{escape(name)}</li>" for name in labels.values())
        + "</ul>",
        "research": "<p>HTTP 状态、Schema 合法性和评分结果可在逐条数据中查询。</p>"
        '<p><a href="interpretation.html">查看结果解读</a> · '
        '<a href="review.html">查看审计与评分修正</a></p>',
        "accounts": report.price_table(list(labels), evidence.prices, language, labels),
        "review": f"<p>机器评分 {evidence.observations:,} 条。独立结果复核覆盖 0 条。</p>"
        + revision_table(matrix, labels),
        "interpretation": "<section data-interpretation-comparison>"
        + comparison
        + "</section>"
        + failure_table(matrix, labels),
    }
    for route in report.PAGES:
        addition = model.get("pages", {}).get(route, {}).get("body", "")
        heading = evidence.title if route == "index" else page_label(route)
        write(language, route, heading, bodies[route] + addition)


def failure_table(matrix, labels):
    statuses = {
        method: Counter(row["http_status"] for row in item["results"].values())
        for method, item in matrix["methods"].items()
    }
    columns = sorted({status for counts in statuses.values() for status in counts if status})
    return "<h2>HTTP 回应分布</h2>" + report.table(
        ["方法", "无回应", *map(str, columns)],
        [
            [escape(labels[m]), counts[None], *(counts[status] for status in columns)]
            for m, counts in statuses.items()
        ],
        attrs="data-query-http-statuses",
    )


def build(output, content, *, home, run, language, profile):
    body = report.ReportBody(
        assemble, pages, report._record_entry, report.RECORD_BODY.manifest_keys
    )
    return report.render(
        body, output, content, home=home, run=run, language=language, profile=profile
    )


def verify_authority(output, profile, home):
    manifest = read_json(output / "report-manifest.json")
    if home is None:
        raise ValueError("Query report verification requires the benchmark home")
    model, content = selected_content(profile)
    if manifest["method_labels"] != {
        method: item["label"] for method, item in model["participants"].items()
    }:
        raise ValueError("Query report method labels differ from the selected profile")
    if (
        manifest["content_sha256"] != digest(content.read_bytes())
        or manifest["dataset_manifest_sha256"]
        != digest((home / "dataset/manifest.json").read_bytes())
        or read_json(output / DATA) != verified_matrix(home, profile, model)
    ):
        raise ValueError("Query report results or population differ from frozen measurements")
    for asset in model.get("assets", []):
        if manifest["files"].get(asset["path"]) != asset["sha256"]:
            raise ValueError("Public report asset differs from its frozen content")


def check(output, *, release=False, visual_receipt=None):
    manifest = read_json(output / "report-manifest.json")
    check_report_identity(output, manifest, "web-extract")
    report.report_editions(manifest)
    report.check_template_pages(output, manifest)
    report.check_page_titles(output, manifest)
    report.check_input_profile(output, manifest)
    if any(manifest.get(key) != value for key, value in report.report_dependencies().items()):
        raise ValueError("Query report assets changed; rebuild required")
    if (output / "style.css").read_text(encoding="utf-8") != report.CSS + "\n" + STYLE.read_text(
        encoding="utf-8"
    ):
        raise ValueError("Query report leaderboard styles changed; rebuild required")
    matrix = read_json(output / DATA)
    labels = manifest["method_labels"]
    report.check_cost_disclosures(
        output,
        manifest,
        plans={method: [value["plan_sha256"]] for method, value in matrix["methods"].items()},
    )
    report.check_price_coverage(output, list(labels), manifest["prices"], "zh", labels)
    if (
        set(labels) != set(matrix["methods"])
        or len(matrix["cases"]) != manifest["case_count"]
        or manifest["observations"] != len(labels) * len(matrix["cases"])
        or any(
            set(value["results"]) != set(matrix["cases"]) for value in matrix["methods"].values()
        )
    ):
        raise ValueError("Query report has an incomplete comparison")
    files = {path.relative_to(output).as_posix() for path in output.rglob("*") if path.is_file()}
    if files != set(manifest["files"]) | {"report-manifest.json"}:
        raise ValueError("Query report has undeclared or missing files")
    for name in files:
        path = output / name
        raw = path.read_bytes()
        if (
            path.is_symlink()
            or report.public_risk(raw)
            or (name in manifest["files"] and digest(raw) != manifest["files"][name])
        ):
            raise ValueError("Unsafe or changed query report file: " + name)
    comparison = BeautifulSoup(metric_table(matrix, labels), "html.parser").table
    check_links(output)
    for route, selector in (
        ("index", "[data-core-metrics]"),
        ("interpretation", "[data-interpretation-comparison]"),
    ):
        document = BeautifulSoup(
            (output / "zh" / (route + ".html")).read_text(encoding="utf-8"), "html.parser"
        )
        if document.select_one(selector + " table") != comparison:
            raise ValueError("Query report comparison differs from the measured results")
    home = BeautifulSoup((output / "zh/index.html").read_text(encoding="utf-8"), "html.parser")
    timings = BeautifulSoup(timing_table(matrix, labels, manifest["prices"]), "html.parser")
    for anchor in timings.select('a[href="accounts.html"]'):
        anchor["href"] = "zh/accounts.html"
    if home.select_one("[data-operating-metrics]") != timings.select_one(
        "[data-operating-metrics]"
    ):
        raise ValueError("Query report latency table differs from the measured results")
    review = BeautifulSoup((output / "zh/review.html").read_text(encoding="utf-8"), "html.parser")
    revision_selector = "[data-query-revision]"
    expected_revision = BeautifulSoup(revision_table(matrix, labels), "html.parser")
    if review.select(revision_selector) != expected_revision.select(revision_selector):
        raise ValueError("Query report revision table differs from frozen scoring")
    expected_failures = BeautifulSoup(failure_table(matrix, labels), "html.parser")
    if document.select_one("[data-query-http-statuses]") != expected_failures.select_one(
        "[data-query-http-statuses]"
    ):
        raise ValueError("Query report HTTP counts differ from the measured results")
    results = BeautifulSoup((output / "zh/results.html").read_text(encoding="utf-8"), "html.parser")
    expected_results = BeautifulSoup(result_table(matrix, labels), "html.parser")
    selector = "[data-query-inventory]"
    if results.select(selector) != expected_results.select(selector):
        raise ValueError("Query report result table differs from the measured results")
    for route in report.PAGES:
        path = output / "zh" / (route + ".html")
        document = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
        notice = document.select_one('[data-evidence-state="query-diagnostic"]')
        if notice is None or notice.get_text(strip=True) != NOTICE["zh"]:
            raise ValueError("Query report diagnostic notice is missing")
        if document.select_one(".query-sidebar .query-track") is None:
            raise ValueError("Query report leaderboard navigation is missing")
        check_presentation(document)
    if release:
        report.check_visual_receipt(output, manifest, visual_receipt)
    return manifest
