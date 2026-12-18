"""Publish a diagnostic view of complete live Web Extract query measurements."""

import json
import zipfile
from collections import Counter
from html import escape, unescape
from pathlib import Path

from bs4 import BeautifulSoup

from harness.record_io import json_dumps
from harness.reporting.links import check as check_links
from harness.reporting.presentation import check_presentation
from harness.reporting.pricing import usd_per_thousand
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


def reader_routes(in_protocol):
    layout = report.page_layout(MODE, in_protocol)
    return tuple(page.key for page in report.variant_for_mode(layout).pages)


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
    dataset = validate_dataset(
        home, profile, require_runtime_evaluator=bool(model.get("evidence_runs"))
    )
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
    cases = {}
    for cid, value in truth.items():
        request = read_json(home / "dataset" / case_input_relative(cid, value))
        cases[cid] = {
            "page_id": value["task"]["page_id"],
            "query_id": value["task"]["queries"][0]["id"],
            "domain": value["domain"],
            "site": value["site"],
            "url": request["url"],
            "query": request["query"],
            "schema": request["schema"],
            "reference": value["values"],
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
            **(
                {"resource_admission": receipt["resource_admission"]}
                if receipt.get("resource_admission")
                else {}
            ),
            **(
                {"admission_correction": receipt["admission_correction"]}
                if receipt.get("admission_correction")
                else {}
            ),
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
    for binding in model.get("saved_query_runs", []):
        from harness.web_extract.saved_query_evidence import load_calls, load_report, load_subagent

        loader = {
            "native-subagent": load_subagent,
            "saved-calls": load_calls,
            "saved-report": load_report,
        }[binding["kind"]]
        options = {"scoring": read_json(profile)["scoring"]} if loader is load_report else {}
        method, value = loader(Path(binding["path"]), binding, home, truth, **options)
        participant = binding.get("participant", method)
        if not isinstance(participant, str) or not participant.strip():
            raise ValueError("Saved query participant must have a nonempty identity")
        if participant in methods:
            raise ValueError("Duplicate saved query participant")
        if binding.get("revised"):
            from harness.web_extract.query_details import read_bound, revised_measurement

            detail = model["query_details"]
            relative = Path(detail["path"])
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("Unsafe query detail index")
            content = read_json(profile)["research_report"]["content"]["path"]
            path = (profile.parent / content).parent / relative
            _, index = read_bound({**detail, "path": str(path)}, {})
            spec = index["methods"][participant]
            if spec["kind"] != "calls" or spec["method"] != method:
                raise ValueError("Revised participant and detail method differ")
            value = revised_measurement(home, truth, value, spec)
        methods[participant] = value
    if not methods or set(methods) != set(model["participants"]):
        raise ValueError("Query report must bind every declared method exactly once")
    matrix = {"cases": cases, "methods": methods}
    instructions = read_json(profile).get("extraction_instructions")
    if instructions:
        matrix["instructions"] = instructions
    if model.get("dataset_edition"):
        matrix["dataset_edition"] = model["dataset_edition"]
        matrix["result_reviews"] = model.get("result_reviews", {})
    if model.get("leaderboard_reports"):
        matrix["leaderboard_reports"] = archived_leaderboard_reports(model)
        bindings = model["leaderboard_reports"]
        if any("comparison_truth" in b for b in bindings):
            shared = set(truth)
            for binding, source in zip(bindings, matrix["leaderboard_reports"], strict=True):
                selection = binding["comparison_truth"]
                path = Path(selection["path"])
                raw = path.read_bytes()
                if path.is_symlink() or digest(raw) != selection["sha256"]:
                    raise ValueError("Comparison task definitions changed")
                if digest(raw) != source["truth_sha256"]:
                    raise ValueError("Comparison truth differs from archived dataset")
                other = json.loads(raw)
                if any(set(other) != set(m["results"]) for m in source["methods"].values()):
                    raise ValueError("Comparison task population differs from archived results")
                shared &= shared_queries(truth, other)
            if not shared:
                raise ValueError("No shared query tasks")
            matrix["shared_queries"] = sorted(shared)
            matrix["comparison_note"] = model["pages"]["index"]["comparison_note"]
    return matrix


def shared_queries(left, right):
    """Compare task inputs, references and grading rules, excluding collection metadata."""
    def contract(row):
        task = {k: v for k, v in row["task"].items()
                if k not in ("catalog_sha256", "live_observation")}
        return {**row, "task": task}

    return {cid for cid in left.keys() & right.keys()
            if contract(left[cid]) == contract(right[cid])}


def home_comparison(board, labels, prices, full):
    if "shared_queries" not in board:
        return full
    ids = board["shared_queries"]
    methods = {}
    for method, item in board["methods"].items():
        results = {cid: item["results"][cid] for cid in ids}
        pages = {}
        for cid, row in results.items():
            pages.setdefault(board["cases"][cid]["page_id"], []).append(row["accepted"])
        methods[method] = {
            **item, "results": results,
            "page_all_correct": {"accepted": sum(all(v) for v in pages.values()),
                                 "total": len(pages)},
        }
    return (
        "<p>" + escape(board["comparison_note"]) + "</p>"
        + f"<h2>共同题目 · {len(ids)} 题</h2>"
        + metric_table({**board, "methods": methods}, labels, prices)
        + f"<details><summary>查看各版本完整成绩 · 每组 {len(board['cases'])} 题</summary>"
        + full + "</details>"
    )


def archived_leaderboard_reports(model):
    """Retain a published edition's scores without applying another edition's tasks."""
    from harness.reporting.publication import archive_inventory

    assets = {item["path"]: item for item in model.get("assets", [])}
    sources = []
    participants = set(model["participants"])
    for binding in model.get("leaderboard_reports", []):
        asset = assets[binding["archive"]]
        path = Path(asset["source"])
        if (not path.is_absolute() or path.is_symlink()
                or digest(path.read_bytes()) != asset["sha256"]):
            raise ValueError("Archived leaderboard requires an immutable absolute asset source")
        with zipfile.ZipFile(path) as bundle:
            raw = bundle.read("report-manifest.json")
            manifest = json.loads(raw)
            if digest(raw) != binding["manifest_sha256"] or manifest["mode"] != MODE:
                raise ValueError("Archived leaderboard report identity differs")
            expected = {**manifest["files"], "report-manifest.json": digest(raw)}
            if archive_inventory(path) != expected:
                raise ValueError("Archived leaderboard files differ from their frozen report")
            matrix = json.loads(bundle.read(DATA))
        if (not matrix["cases"] or not binding["methods"]
                or len(matrix["cases"]) != manifest["case_count"]):
            raise ValueError("Archived leaderboard task population differs")
        source = {"archive": binding["archive"], "manifest_sha256": digest(raw),
                  "methods": {}, "labels": {}, "prices": {}}
        if "comparison_truth" in binding:
            truth_path = Path(binding["comparison_truth"]["path"])
            dataset = truth_path.parent.parent / "manifest.json"
            if (truth_path.parts[-2:] != ("dataset", "ground-truth.json")
                    or dataset.is_symlink() or not dataset.is_file()):
                raise ValueError("Comparison truth requires the archived dataset manifest")
            dataset_bytes = dataset.read_bytes()
            if digest(dataset_bytes) != manifest.get("dataset_manifest_sha256"):
                raise ValueError("Comparison dataset differs from the archived edition")
            source["truth_sha256"] = json.loads(dataset_bytes)["files"][
                "dataset/ground-truth.json"
            ]["sha256"]
        for method, selection in binding["methods"].items():
            participant = selection["participant"]
            value = matrix["methods"][method]
            if participant in participants or set(value["results"]) != set(matrix["cases"]):
                raise ValueError("Archived leaderboard participant or population differs")
            participants.add(participant)
            pages = {}
            for cid, case in matrix["cases"].items():
                pages.setdefault(case["page_id"], []).append(value["results"][cid]["accepted"])
            if (value["page_all_correct"]["accepted"] != sum(all(v) for v in pages.values())
                    or value["page_all_correct"]["total"] != len(pages)):
                raise ValueError("Archived leaderboard page scores differ")
            if manifest["method_labels"][method] != selection["source_label"]:
                raise ValueError("Archived leaderboard source method differs")
            if not isinstance(selection.get("replace_current", False), bool):
                raise ValueError("replace_current must be a boolean")
            if selection.get("replace_current"):
                if method not in model["participants"]:
                    raise ValueError("Replacement requires the same original method")
                source.setdefault("replaces", {})[participant] = method
                if model.get("result_reviews"):
                    if method not in matrix.get("result_reviews", {}):
                        raise ValueError("Replacement requires its own review coverage")
                    source.setdefault("reviews", {})[participant] = matrix["result_reviews"][method]
            if matrix.get("dataset_edition"):
                source["dataset_edition"] = matrix["dataset_edition"]
            source["methods"][participant] = value
            source["labels"][participant] = selection["label"]
            source["prices"][participant] = manifest["prices"][method]
        sources.append(source)
    return sources


def leaderboard_view(matrix, labels, prices):
    """Compose summary rows only; each edition keeps its original case-detail authority."""
    methods, labels, prices = dict(matrix["methods"]), dict(labels), dict(prices)
    editions = dict.fromkeys(methods, matrix.get("dataset_edition"))
    for source in matrix.get("leaderboard_reports", []):
        for participant, previous in source.get("replaces", {}).items():
            if previous not in methods or participant not in source["methods"]:
                raise ValueError("Missing or duplicate leaderboard replacement")
            for mapping in (methods, labels, prices, editions):
                mapping.pop(previous)
        editions.update(dict.fromkeys(source["methods"], source.get("dataset_edition")))
        methods.update(source["methods"])
        labels.update(source["labels"])
        prices.update(source["prices"])
    if any(editions.values()) and not all(
        isinstance(v, str) and v.strip() for v in editions.values()
    ):
        raise ValueError("Each ranked configuration needs a dataset edition")
    return {**matrix, "methods": methods, "editions": editions}, labels, prices


def metric_table(matrix, labels, prices=None):
    show_coverage = any(
        row.get("elapsed_seconds") is None
        for method in matrix["methods"].values()
        for row in method["results"].values()
    )
    records = []
    for method, value in matrix["methods"].items():
        results = value["results"].values()
        total = len(value["results"])
        accepted = sum(row["accepted"] for row in results)
        pages = value["page_all_correct"]
        label = escape(labels[method])
        edition = matrix.get("editions", {}).get(method)
        if edition:
            label = (
                f'<span class="edition-label"><span>{label}</span> '
                f'<sup class="dataset-edition" title="题集版本">{escape(edition)}</sup></span>'
            )
        times = sorted(r["elapsed_seconds"] for r in results
                       if r.get("elapsed_seconds") is not None)
        stats = report.latency_stats(times)
        price = prices[method] if prices else {}
        conversion = price.get("list_price_conversion")
        amount = usd_per_thousand(**conversion)[0] if conversion else None
        quote = report.price_quote(price, "zh") if price else "—"
        if price.get("cost_unavailable") and not conversion:
            quote = "—"
        partial, partial_amount = report.component_quote(price, "zh")
        records.append(
            (
                accepted / total,
                [
                    label,
                    f"{accepted} / {total}",
                    f"{accepted / total:.2%}",
                    f"{pages['accepted']} / {pages['total']}",
                    *[report.record_metric(t) for t in stats],
                    report.link_quote(price, quote),
                    report.link_quote(price, partial),
                    *([f"{len(times)} / {total}"] if show_coverage else []),
                    str(sum(row["structured"] for row in results)),
                    str(sum(row["http_status"] is None for row in results))
                    if value.get("http_status_applicable", True)
                    else "—",
                ],
                [*stats, amount, partial_amount],
            )
        )
    records.sort(key=lambda item: (-item[0], unescape(item[1][0]).strip()))
    return report.record_comparison(
        [
            "方法",
            "正确 / 全部",
            "查询准确率 ↑",
            "全对网页 / 全部",
            "平均（秒）",
            "P50（秒）",
            "P95（秒）",
            "提取参考价<br><small>美元／1,000 次</small>",
            "仅分项估价<br><small>美元／1,000 次</small>",
            *(["计时 / 全部"] if show_coverage else []),
            "结构化回包",
            "无 HTTP 回应",
        ],
        [row for _, row, _ in records],
        {
            2: ("query-accuracy", "max", [n for n, _, _ in records]),
            **{
                4 + i: (name, "neutral", [stats[i] for _, _, stats in records])
                for i, name in enumerate(("mean", "p50", "p95"))
            },
        },
        pin_method=True,
        sort_values={i + 4: [stats[i] for _, _, stats in records] for i in (3, 4)},
        rank_column=2,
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
    from harness.web_extract import query_details

    detail_pages, detail_receipts = query_details.assemble(
        matrix, model, content, home, output=output
    )
    matrix, task_receipts = query_details.public_tasks(matrix, output=output)
    save_json(output / DATA, matrix)

    in_protocol = model.get("review_in_protocol") is True
    if in_protocol and ("review" in model["pages"] or revision_table(matrix, labels)
                        or any(v["reviewed"] for v in model.get("result_reviews", {}).values())):
        raise ValueError("A separate review page is required for substantive review records")
    navigation = [
        {"route": route, "label": page_label(route), "primary": route in PRIMARY_ROUTES}
        for route in (
            *PRIMARY_ROUTES,
            *(route for route in report.PAGES if route not in PRIMARY_ROUTES),
        ) if route in reader_routes(in_protocol)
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
        public_receipts=[profile_view, *task_receipts, *detail_receipts],
        observations=len(matrix["cases"]) * len(labels),
        planned_methods=list(labels),
        title=model["title"],
        details={**matrix, "detail_pages": detail_pages},
        manifest={
            "query_detail_renderer_sha256": digest(Path(query_details.__file__).read_bytes()),
            "query_detail_cases": {cid: query_details.case_route(cid) for cid in detail_pages}
            if detail_pages
            else {},
        },
        page_options={"notice": NOTICE[language], "sidebar": SIDEBAR, "navigation": navigation,
                      "review_in_protocol": in_protocol},
    )


def dataset_page(cases, detail_pages=()):
    """Expose the frozen tasks through the shared searchable inventory and native details."""

    def details(label, value, attribute):
        text = escape(json_dumps(value, ensure_ascii=False, indent=2))
        return f"<details {attribute}><summary>{label}</summary><pre>{text}</pre></details>"

    rows = []
    for cid, case in cases.items():
        url = escape(case["url"], quote=True)
        rows.append(
            [
                ('<a href="' + detail_pages[cid] + '.html">' + f"<code>{escape(cid)}</code></a>")
                if cid in detail_pages
                else f"<code>{escape(cid)}</code>",
                escape(case["page_id"]) + "<br><small>" + escape(case["domain"]) + "</small>",
                f'<a href="{url}" target="_blank" rel="noopener noreferrer">{url}</a>',
                "<code>"
                + escape(case["query_id"])
                + "</code>"
                + "<details data-query-text><summary>"
                + report.message("query_dataset_view_query", "zh")
                + "</summary><p>"
                + escape(case["query"])
                + "</p></details>",
                details(
                    report.message("query_dataset_view_schema", "zh"),
                    case["schema"],
                    "data-query-schema",
                )
                + details(
                    report.message("query_dataset_view_reference", "zh"),
                    case["reference"],
                    "data-query-reference",
                ),
            ]
        )
    return (
        "<section data-query-dataset>"
        + "<p>"
        + report.message(
            "query_dataset_summary",
            "zh",
            cases=len(cases),
            pages=len({c["page_id"] for c in cases.values()}),
        )
        + "</p>"
        + report.dataset_controls("zh")
        + report.table(
            report.message("query_dataset_headers", "zh"),
            rows,
            inventory=True,
            attrs="data-dataset-inventory data-sortable",
        )
        + '<p><a href="../data/query-results.json">'
        + report.message("query_dataset_download", "zh")
        + "</a></p>"
        + "</section>"
    )


def check_dataset_page(document, cases, detail_pages=()):
    expected = BeautifulSoup(
        report.page(
            "zh",
            "dataset",
            page_label("dataset"),
            dataset_page(cases, detail_pages),
            state=MODE,
        ),
        "html.parser",
    )
    if document.select("[data-query-dataset]") != expected.select("[data-query-dataset]"):
        raise ValueError("Query dataset inventory or task details differ from frozen inputs")


def audit_reviews(model, matrix, labels):
    """Keep historical coverage alongside the replacement runs on the audit page."""
    reviews = dict(model.get("result_reviews") or {})
    methods = dict(matrix["methods"])
    labels = dict(labels)
    for source in matrix.get("leaderboard_reports", []):
        for current in source.get("replaces", {}):
            if reviews:
                reviews[current] = source["reviews"][current]
            methods[current] = source["methods"][current]
            labels[current] = source["labels"][current]
    return review_table({"result_reviews": reviews}, labels, methods)


def review_table(model, labels, methods):
    reviews = model.get("result_reviews")
    if not reviews:
        return ""
    if set(reviews) != set(labels):
        raise ValueError("Review coverage must name every participant")
    rows = []
    for method, label in labels.items():
        item = reviews[method]
        if (
            type(item["total"]) is not int
            or type(item["reviewed"]) is not int
            or item["total"] != len(methods[method]["results"])
            or not 0 <= item["reviewed"] <= item["total"]
        ):
            raise ValueError("Invalid review coverage")
        rows.append(
            [
                escape(label),
                escape(item["status"]),
                f"{item['reviewed']} / {item['total']}",
                escape(item["scope"]),
                escape(item["remaining"]),
            ]
        )
    return (
        "<section data-query-reviews><h2>结果审核状态</h2>"
        + report.table(report.message("query_review_headers", "zh"), rows)
        + "</section>"
    )


def result_cell(result, *, http_status_applicable=True):
    verdict = "正确" if result["accepted"] else "未通过"
    http = (result["http_status"] or "无回应") if http_status_applicable else "原生子任务"
    seconds = result["elapsed_seconds"]
    timer = f"{seconds:.2f} 秒" if seconds is not None else "—"
    stage = result["failure_stage"] if not result["accepted"] else ""
    return f"{verdict} · {http} · {timer}" + (f" · {escape(stage)}" if stage else "")


def query_controls(labels):
    if len(labels) < 2:
        return ""
    options = "".join(
        f'<option value="{escape(key)}">{escape(label)}</option>' for key, label in labels.items()
    )
    choices = "".join(
        f'<label><input type="checkbox" value="{escape(key)}">{escape(label)}</label>'
        for key, label in labels.items()
    )
    return (
        "<details data-case-comparison><summary>对比同一道题的结果</summary>"
        '<div class="query-pair"><label>基准方法<select data-comparison-baseline>'
        + options
        + "</select></label><label>筛选条件<select data-comparison-relation>"
        '<option value="different">通过结果有分歧</option>'
        '<option value="baseline_only">基准通过，至少一个对照未通过</option>'
        '<option value="comparison_only">基准未通过，至少一个对照通过</option>'
        '<option value="all_pass">所选方法全部通过</option>'
        '<option value="all_fail">所选方法全部未通过</option>'
        '<option value="">查看全部题目</option></select></label></div>'
        "<fieldset data-query-choices><legend>对照方法（可多选）</legend>"
        + choices
        + '</fieldset><button type="button" data-query-all>全选对照</button> '
        '<button type="button" data-query-clear>清空对照</button></details>'
    )


def result_table(matrix, labels, detail_pages=()):
    from harness.web_extract.query_details import method_anchor

    table = BeautifulSoup(
        report.table(
            ["案例 ID", "查询", *map(escape, labels.values())],
            [
                [
                    f"<code>{escape(cid)}</code>",
                    escape(case["query_id"]),
                    *(
                        (
                            '<a data-query-detail-link href="'
                            + detail_pages[cid]
                            + ".html#"
                            + method_anchor(method)
                            + '">'
                            if cid in detail_pages
                            else ""
                        )
                        + result_cell(
                            matrix["methods"][method]["results"][cid],
                            http_status_applicable=matrix["methods"][method].get(
                                "http_status_applicable", True
                            ),
                        )
                        + ("</a>" if cid in detail_pages else "")
                        for method in labels
                    ),
                ]
                for cid, case in matrix["cases"].items()
            ],
            inventory=True,
            attrs="data-query-inventory data-sortable",
        ),
        "html.parser",
    )
    for (cid, _case), row in zip(matrix["cases"].items(), table.select("tbody tr"), strict=True):
        row["data-case"] = cid
        row["data-search"] = " ".join(
            [cid, *[str(_case.get(k, "")) for k in ("query_id", "url", "query", "site", "domain")]]
        ).lower()
        for method, cell in zip(labels, row.select("td")[2:], strict=True):
            cell["data-case"] = cid
            cell["data-method"] = method
            cell["data-status"] = (
                "pass" if matrix["methods"][method]["results"][cid]["accepted"] else "fail"
            )
    return (
        '<form data-query-controls class="controls"><label>'
        + '搜索题目、网址或案例 ID<input type="search"></label>'
        + '<button type="reset">重置筛选</button>'
        + query_controls(labels)
        + '<output aria-live="polite"></output></form>'
        + str(table)
    )


def pages(evidence, language, write):
    matrix, labels, model = evidence.details, evidence.labels, evidence.model
    methods = matrix["methods"]
    board, board_labels, board_prices = leaderboard_view(matrix, labels, evidence.prices)
    comparison = metric_table(board, board_labels, board_prices)
    cases = matrix["cases"]
    detail_pages = evidence.manifest.get("query_detail_cases", {})

    in_protocol = model.get("review_in_protocol") is True
    bodies = {
        "index": "<section data-core-metrics>"
        + home_comparison(board, board_labels, board_prices, comparison)
        + "</section>"
        + "<p>同页所有查询都答对才计为全对网页。平均、P50（中位数）和 P95 均含失败请求，"
        "按每题最后一次调用统计。</p>"
        "<p>提取参考价按每千次网页提取折算，区间来自不同月付套餐用满额度后的单价，按下限排序。"
        "分项只算标注的费用，无法换算的项目用破折号表示。"
        '<a href="accounts.html">查看各档月费、用量和官网来源</a>。</p>'
        + (
            "<p>成绩采用机器评分，各方法的复核范围不同。"
            '<a href="review.html">查看审计与修正</a>。</p>'
            if model.get("result_reviews") and not in_protocol
            else ""
        ),
        "dataset": dataset_page(cases, detail_pages),
        "results": result_table(matrix, labels, detail_pages),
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
        + (
            '<a href="protocol.html">查看评测方法</a></p>'
            if in_protocol
            else '<a href="review.html">查看审计与评分修正</a></p>'
        ),
        "accounts": report.price_table(list(labels), evidence.prices, language, labels),
        "review": f"<p>机器评分 {evidence.observations:,} 条。</p>"
        + audit_reviews(model, matrix, labels)
        + revision_table(matrix, labels),
        "interpretation": failure_breakdown(
            matrix, labels, matrix.get("detail_pages"), model.get("failure_audits", {})
        )
        + "<details><summary>查看 HTTP 状态分布（含通过的请求）</summary>"
        + failure_table(matrix, labels)
        + "</details>",
    }
    for route in reader_routes(in_protocol):
        addition = model.get("pages", {}).get(route, {}).get("body", "")
        heading = evidence.title if route == "index" else page_label(route)
        write(language, route, heading, bodies[route] + addition)
    if matrix.get("detail_pages"):
        from harness.web_extract.query_details import case_body

        for cid, record in matrix["detail_pages"].items():
            write(
                language,
                "results",
                report.message("query_detail_title", language, query=cases[cid]["query_id"]),
                case_body(cid, cases[cid], record, labels, instructions=matrix.get("instructions")),
                detail_file=detail_pages[cid],
            )


def failure_reason(value):
    """Use the scored answer first, then explicit diagnostics from failed calls."""
    from harness.web_extract.pipeline import decoded_response
    from harness.web_extract.query_details import diagnostic_stage

    summary = value["summary"]
    if summary.get("failure_stage") == "source":
        return "来源核验未通过"
    if not value["actual_available"]:
        return "缺少可核对的原始答案"
    stage = diagnostic_stage(value)
    if stage in {"partial_fields", "fields"}:
        states = {field["state"] for field in value.get("field_checks", [])}
        if not states.intersection({"different", "missing", "extra"}):
            return "缺少字段差异证据"
    error = str(value.get("errors") or "")
    if value.get("actual") is None and "wall-clock deadline exceeded" in error:
        return "超时"
    if stage not in {"provider_response", "content_or_runtime", "unspecified"}:
        return {
            "fields": "字段值与参考不符",
            "empty_values": "字段全空",
            "partial_fields": "部分字段匹配",
            "invalid_structure": "结构不符",
            "invalid_json": "JSON 无法解析",
            "client_transport": "连接中断或无响应",
            "timeout": "超时",
            "provider_fetch": "抓页报错",
            "challenge": "验证未通过",
            "target_restricted": "域名受限",
            "unsupported_media": "文件类型不支持",
            "fetch_configuration": "抓取配置被拒",
            "generation": "模型生成报错",
            "extraction": "提取服务报错",
            "model_capacity": "内容超过提取上限",
        }.get(stage, stage)
    raw = value.get("raw_response")
    payload = decoded_response(raw) if isinstance(raw, str) else raw
    data = payload if isinstance(payload, dict) else {}
    if "RPCError: [" in error and "structuredContent" in error:
        return "服务校验拒绝空值" if "received null" in error else "服务端结构校验失败"
    if "RPCError: Navigation start timed out" in error:
        return "超时"
    if "Session with given id not found" in error:
        return "浏览器会话丢失"
    if error.startswith("Received HTTP 403 for "):
        return "目标页拒绝访问"
    native = data.get("native")
    if isinstance(native, dict):
        if str(native.get("error")).startswith("Blocked by anti-bot protection"):
            return "工具报告反爬拦截"
        if "Page.goto: Timeout " in str(native.get("error")):
            return "超时"
        if "Failed on navigating ACS-GOTO" in str(native.get("error")):
            return "浏览器加载或读页失败"
        if native.get("extracted_content") == []:
            return "提取记录列表为空"
        if isinstance(native.get("response"), dict):
            data = native["response"]
    code = str(data.get("code") or data.get("title"))
    errors = data.get("errors")
    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
        data = errors[0]
    message = str(data.get("message") or data.get("error"))
    for token, reason in (
        ("The fetch service is temporarily unavailable", "抓取服务暂不可用"),
        ("We apologize for the inconvenience but we do not support this site", "服务不支持该站点"),
        ("The page content is too large to process within the AI model", "超出模型上下文"),
        ("The execution context was destroyed", "浏览器执行环境已销毁"),
        ("Network connection", "连接中断或无响应"),
        ("A timeout was reached", "超时"),
        ("fetch timed out", "超时"),
        ("Could not connect to the requested URL", "目标网址连接失败"),
        ("The fetched URL did not return content", "网页内容无法转换"),
        ("Failed to scrape after", "浏览器加载或读页失败"),
        ("Attempt 1 failed: Page.", "浏览器加载或读页失败"),
    ):
        if message.startswith(token):
            return reason
    status = summary.get("http_status")
    return {
        "INVALID_BODY_PROPERTY": "请求参数被拒",
        "REQUEST_FAILED_AFTER_TOO_MANY_RETRIES": "重试耗尽",
        "RATE_LIMIT_EXCEEDED": "请求限流",
        "PARSE_FAILED": "解析失败",
        "SCRAPE_ALL_ENGINES_FAILED": "所有抓取引擎失败",
        "SCRAPE_UNSUPPORTED_FILE_ERROR": "文件类型不支持",
    }.get(code, f"HTTP {status}，无结构化答案" if status else "未记录 HTTP 状态和答案")


def failure_signal(value):
    """Keep explicit page failures alongside any fields retained for scoring."""
    from harness.web_extract.pipeline import decoded_response

    reason = failure_reason(value)
    summary = value["summary"]
    if (
        summary.get("failure_stage") == "provider_response"
        and summary.get("structured") is False
        and value.get("actual") is not None
    ):
        raw = value.get("raw_response")
        payload = decoded_response(raw) if isinstance(raw, str) else raw
        if isinstance(payload, dict) and {"content", "headers"} <= payload.keys():
            status = payload.get("statusCode")
            if type(status) is int and 400 <= status < 600:
                return "网页状态异常", f"网页状态 {status} · {reason}"
    return reason, reason


def failure_breakdown(matrix, labels, details, audits):
    from harness.web_extract.query_details import case_route, method_anchor

    if not details:
        if audits:
            raise ValueError("Failure audit requires case evidence")
        return ""
    groups = {
        "连接或超时": (
            "客户端连接中断，或调用、导航、提取超过时限。断开方可能未知。",
            {"连接中断或无响应", "超时"},
        ),
        "抓页或访问": (
            "回包记录网页状态为 4xx 或 5xx，或工具报告访问、加载、验证、浏览器会话异常。",
            {
                "网页状态异常",
                "抓页报错",
                "验证未通过",
                "域名受限",
                "工具报告反爬拦截",
                "目标网址连接失败",
                "浏览器加载或读页失败",
                "所有抓取引擎失败",
                "浏览器执行环境已销毁",
                "浏览器会话丢失",
                "目标页拒绝访问",
                "抓取服务暂不可用",
            },
        ),
        "请求受限": (
            "接口拒绝参数、抓取设置、站点或文件类型，或触发限流。",
            {"请求参数被拒", "请求限流", "抓取配置被拒", "文件类型不支持", "服务不支持该站点"},
        ),
        "提取或生成": (
            "工具明确报告解析、格式转换、模型生成错误或内容超限。空列表不计入。",
            {
                "模型生成报错",
                "提取服务报错",
                "解析失败",
                "网页内容无法转换",
                "超出模型上下文",
                "内容超过提取上限",
            },
        ),
        "格式错误": (
            "无法解析 JSON，或返回值未通过服务端或题目规定的结构校验。",
            {"结构不符", "JSON 无法解析", "服务校验拒绝空值", "服务端结构校验失败"},
        ),
        "字段全空": (
            "结构合规，但对象为空或顶层字段均为 null、空字符串、空数组或空对象。",
            {"字段全空"},
        ),
        "部分匹配": (
            "结构校验通过，至少一个顶层字段匹配参考答案，也有字段不同、缺失或多出。",
            {"部分字段匹配"},
        ),
        "无字段匹配": (
            "结构校验通过且字段不全为空，但逐字段核对时没有匹配项。",
            {"字段值与参考不符"},
        ),
        "来源不符": (
            "记录明确标为来源核验失败。即使内容相同，也不能由其他网页或视图代答。",
            {"来源核验未通过"},
        ),
        "环节未明": (
            "只有错误页、空记录列表、重试耗尽或缺少关键证据。需查上游响应和分阶段日志。",
            set(),
        ),
    }
    by_reason = {reason: name for name, (_, reasons) in groups.items() for reason in reasons}
    headers = [
        escape(name)
        + '<small><button type="button" data-failure-help="'
        + escape(name)
        + '" data-definition="'
        + escape(note)
        + '" aria-expanded="false" aria-controls="failure-definition'
        + '" aria-label="解释'
        + escape(name)
        + '">?</button></small>'
        for name, (note, _) in groups.items()
    ]
    rows, panels, sections = [], [], []
    total = 0
    numbers = []

    def drill(method, title, buckets, note=""):
        count = sum(map(len, buckets.values()))
        if not count:
            return 0
        key = f"failure-{len(panels)}"
        heading = escape(labels[method] + " · " + title)
        body = ""
        for reason, ids in sorted(buckets.items(), key=lambda item: -len(item[1])):
            links = " · ".join(
                f'<a href="{case_route(cid)}.html#{method_anchor(method)}">'
                + escape(matrix["cases"][cid]["query_id"])
                + "</a>"
                for cid in ids
            )
            body += f"<h4>{escape(reason)}（{len(ids)}）</h4><p>{links}</p>"
        panels.append(
            f'<aside popover="auto" id="{key}" aria-label="{heading}" class="failure-panel">'
            f'<button popovertarget="{key}" popovertargetaction="hide">关闭</button>'
            f"<h3>{heading}（{count}）</h3>{note}{body}</aside>"
        )
        return (
            f'<button class="failure-count" popovertarget="{key}" '
            f'aria-label="{heading}，{count} 题">{count}</button>'
        )

    for method, item in matrix["methods"].items():
        failed = {cid for cid, row in item["results"].items() if not row["accepted"]}
        total += len(failed)
        counts = {name: {} for name in groups}
        audit = audits.get(method)
        findings = {}
        if audit:
            for g in audit["groups"]:
                for cid in g["cases"]:
                    if cid in findings:
                        raise ValueError("Failure audit must partition the measured failures")
                    findings[cid] = g["label"]
            if set(findings) != failed:
                raise ValueError("Failure audit must partition the measured failures")
        for cid in sorted(failed):
            reason, detail = failure_signal(details[cid]["methods"][method])
            group = by_reason.get(reason, "环节未明")
            if audit:
                detail += " · 专项排查中归为" + findings[cid]
            counts[group].setdefault(detail, []).append(cid)
        numbers.append([len(failed), *(sum(map(len, v.values())) for v in counts.values())])
        rows.append(
            [escape(labels[method]), len(failed), *(drill(method, k, v) for k, v in counts.items())]
        )
        if audit:
            actions = any("action" in g for g in audit["groups"])
            findings_rows = []
            for g in audit["groups"]:
                note = escape(g["note"])
                action = escape(g["action"]) if actions else ""
                context = f"<p>{note}</p>" + (f"<p>{action}</p>" if action else "")
                findings_rows.append(
                    [
                        escape(g["label"]),
                        drill(method, g["label"], {g["label"]: g["cases"]}, context),
                        *(
                            [
                                escape(g["basis"])
                                + "<small>建议跟进 · "
                                + escape(g["owner"])
                                + "</small>"
                            ]
                            if actions
                            else []
                        ),
                        note,
                        *([action] if actions else []),
                    ]
                )
            anchor = ' id="diagnosis"' if not sections else ""
            sections.append(
                f"<h2{anchor}>{escape(labels[method])} · {len(failed)} 题排查结果</h2>"
                f"<p>{escape(audit['summary'])}</p>"
                + (f"<p>{escape(audit['evidence'])}</p>" if audit.get("evidence") else "")
                + report.table(
                    ["主要问题", "题数", "定位依据", "具体发现", "下一步与验收方法"]
                    if actions
                    else ["主要问题", "题数", "判断依据"],
                    findings_rows,
                    attrs="data-diagnosis-actions" if actions else "",
                )
            )
    if set(audits) - set(labels):
        raise ValueError("Unknown failure audit participant")
    return (
        '<section data-query-failures id="failures"><h2>未通过的题目按什么归类？</h2>'
        f"<p>共 {total:,} 条，每种方法每题只计一次。先看来源核验和网页错误，再查调用报错、"
        "结构与字段。字段全空、部分匹配和无字段匹配只说明答案差异，不能单凭它们判断根因。</p>"
        "<p>悬停列名或点问号看定义。点题数查看细分记录和逐题证据。</p>"
        '<aside popover="manual" role="tooltip" id="failure-definition" data-failure-definition>'
        "<strong></strong><span></span></aside>"
        + report.table(
            ["方法", "未通过", *headers],
            rows,
            pin_method=True,
            attrs="data-sortable",
            sort_values={i + 1: values for i, values in enumerate(zip(*numbers, strict=True))},
        )
        + "".join(sections + panels)
        + "</section>"
    )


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
            if matrix["methods"][m].get("http_status_applicable", True)
            else [escape(labels[m]), "—", *("—" for _ in columns)]
            for m, counts in statuses.items()
        ],
        attrs="data-query-http-statuses",
    )


def build(output, content, *, home, run, language, profile):
    body = report.ReportBody(
        assemble,
        pages,
        report._record_entry,
        (*report.RECORD_BODY.manifest_keys, "query_detail_cases", "query_detail_renderer_sha256"),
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
    from harness.web_extract import query_details

    original = verified_matrix(home, profile, model)
    matrix, task_receipts = query_details.public_tasks(original)
    declared_tasks = [
        r for r in manifest["public_evidence_views"]
        if r["path"].startswith(query_details.TASK_VIEWS)
    ]
    if declared_tasks != task_receipts or any(
        digest((output / r["path"]).read_bytes()) != r["published_sha256"]
        for r in task_receipts
    ):
        raise ValueError("Query task public views differ from frozen evidence")
    if (
        manifest["content_sha256"] != digest(content.read_bytes())
        or manifest["dataset_manifest_sha256"]
        != digest((home / "dataset/manifest.json").read_bytes())
        or read_json(output / DATA) != matrix
    ):
        raise ValueError("Query report results or population differ from frozen measurements")
    in_protocol = model.get("review_in_protocol") is True
    if manifest["template"]["variant"] != report.page_layout(MODE, in_protocol):
        raise ValueError("Query layout differs from the selected report")
    for route in ("index", "protocol" if in_protocol else "review"):
        document = BeautifulSoup(
            (output / "zh" / (route + ".html")).read_text(encoding="utf-8"), "html.parser"
        )
        expected = BeautifulSoup(
            ""
            if route != "review"
            else audit_reviews(model, matrix, manifest["method_labels"]),
            "html.parser",
        )
        if document.select("[data-query-reviews]") != expected.select("[data-query-reviews]"):
            raise ValueError("Query review status differs from bound review evidence")
    details, receipts = query_details.assemble(original, model, content, home)
    if manifest["prices"] != model["prices"]:
        raise ValueError("Query pricing differs from the bound sources")
    section = failure_breakdown(
        matrix, manifest["method_labels"], details, model.get("failure_audits", {})
    )
    actual = BeautifulSoup(
        (output / "zh/interpretation.html").read_text(encoding="utf-8"), "html.parser"
    )
    expected = BeautifulSoup(
        report.page("zh", "interpretation", "", section, state=MODE), "html.parser"
    )
    if actual.select("[data-query-failures]") != expected.select("[data-query-failures]"):
        raise ValueError("Failure counts or case evidence differ from the frozen results")
    if details is not None:
        for cid, record in details.items():
            path = output / (
                "public-evidence/query-details/" + query_details.case_route(cid) + ".json"
            )
            if read_json(path) != record:
                raise ValueError("Query detail answer or evidence differs from frozen sources")
        declared = [
            r
            for r in manifest["public_evidence_views"]
            if r["path"].startswith("public-evidence/query-details/")
        ]
        if declared != receipts:
            raise ValueError("Query detail public views differ from frozen evidence")
    elif manifest.get("query_detail_cases"):
        raise ValueError("Query detail pages have no frozen source authority")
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
    board, board_labels, board_prices = leaderboard_view(matrix, labels, manifest["prices"])
    comparison = metric_table(board, board_labels, board_prices)
    check_links(output)
    home_page = BeautifulSoup((output / "zh/index.html").read_text(encoding="utf-8"), "html.parser")
    expected = home_comparison(board, board_labels, board_prices, comparison)
    section = BeautifulSoup(f"<section data-core-metrics>{expected}</section>", "html.parser")
    if home_page.select("[data-core-metrics]") != [section.section]:
        raise ValueError("Query report comparison differs from the measured results")
    document = BeautifulSoup(
        (output / "zh/interpretation.html").read_text(encoding="utf-8"), "html.parser"
    )
    if document.select("[data-interpretation-comparison], table[data-rank-column]"):
        raise ValueError("Query interpretation repeats the overview comparison")
    in_protocol = manifest["template"]["variant"] == "query-protocol"
    if in_protocol and (output / "zh/review.html").exists():
        raise ValueError("Unexpected standalone review page")
    route = "protocol" if in_protocol else "review"
    review = BeautifulSoup((output / f"zh/{route}.html").read_text(encoding="utf-8"), "html.parser")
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
    expected_results = BeautifulSoup(
        report.page(
            "zh",
            "results",
            page_label("results"),
            result_table(matrix, labels, manifest.get("query_detail_cases", {})),
            state=MODE,
        ),
        "html.parser",
    )
    selector = "[data-query-controls], [data-query-inventory]"
    if results.select(selector) != expected_results.select(selector):
        raise ValueError("Query report result table differs from the measured results")
    check_dataset_page(
        BeautifulSoup((output / "zh/dataset.html").read_text(encoding="utf-8"), "html.parser"),
        matrix["cases"],
        manifest.get("query_detail_cases", {}),
    )
    for route in reader_routes(in_protocol):
        path = output / "zh" / (route + ".html")
        document = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
        notice = document.select_one('[data-evidence-state="query-diagnostic"]')
        if notice is None or notice.get_text(strip=True) != NOTICE["zh"]:
            raise ValueError("Query report diagnostic notice is missing")
        if document.select_one(".query-sidebar .query-track") is None:
            raise ValueError("Query report leaderboard navigation is missing")
        check_presentation(document)
    if manifest.get("query_detail_cases"):
        from harness.web_extract import query_details
        from harness.web_extract.query_details import case_route, check_pages

        if manifest.get("query_detail_renderer_sha256") != digest(
            Path(query_details.__file__).read_bytes()
        ):
            raise ValueError("Query detail renderer changed; rebuild required")
        if manifest["query_detail_cases"] != {cid: case_route(cid) for cid in matrix["cases"]}:
            raise ValueError("Query detail route inventory differs")
        check_pages(output, matrix, labels)
    if release:
        report.check_visual_receipt(
            output, manifest, visual_receipt, routes=reader_routes(in_protocol)
        )
    return manifest
