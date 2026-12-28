"""Shared report roles over the selected benchmark's metric definitions."""

from pathlib import Path
from statistics import median

from bs4 import BeautifulSoup

from harness.browser_engine.pipeline import BENCHMARKS, plan, saved
from harness.record_io import file_sha256, read_json, write_json
from harness.reporting import shell
from harness.reporting.presentation import esc
from harness.reporting.release_check import ReleaseRules, validate_release
from harness.reporting.style import STYLE
from harness.reporting.templates import Page, TrackTemplate, Variant, check_page, compose
from harness.results.export import distribution

PAGES = [
    Page(k, k, path, title)
    for k, path, title in [
        ("home", "index.html", "Results"),
        ("datasets", "datasets.html", "Inputs"),
        ("methodology", "methodology.html", "Methodology"),
        ("results", "trials.html", "Trials"),
        ("reproduce", "reproduce.html", "Reproduce"),
    ]
]
TEMPLATE = TrackTemplate(
    "browser-engine",
    1,
    (Variant("local", 1, tuple(PAGES), frozenset({"review", "changes", "interpretation"})),),
)


def pages(data, lang):
    meta = data["plan"]
    adapter = BENCHMARKS.get(meta["benchmark"])
    messages = read_json(Path(__file__).with_name("messages.json"))

    def t(s):
        return messages[s] if lang == "zh" else s

    prefix = "zh-" if lang == "zh" else ""
    names = {k: esc(v["name"] + " " + v["version"]) for k, v in meta["binaries"].items()}
    labels = {
        k: t(label) + " (" + t(unit if unit != "mib" else "MiB") + ")"
        for k, (label, unit, _) in adapter.METRICS.items()
    }
    scores = data["scores"]
    winners = shell.numeric_winners(scores.values(), adapter.DIRECTIONS)
    rows = []
    trials = []
    stats = []
    for key in sorted(
        names,
        key=lambda k: scores[k][next(iter(labels))],
        reverse=adapter.DIRECTIONS[next(iter(labels))] == "max",
    ):
        cells = ""
        for metric, label in labels.items():
            value = scores[key][metric]
            cells += shell.numeric_cell(
                f"{value:,.2f}",
                value,
                metric,
                adapter.DIRECTIONS[metric],
                winners.get(metric) == value,
            )
            values = [
                row["values"][metric]
                for row in data["rows"]
                if row["method"] == key and metric in row["values"]
            ]
            d = distribution(values)
            stats.append(
                shell.cells(
                    [
                        names[key],
                        label,
                        str(d["n"]),
                        *(f"{d[k]:,.2f}" for k in ("mean", "p50", "p95")),
                    ]
                )
            )
        rows.append(f'<tr><td data-sort-text="{names[key]}">{names[key]}</td>{cells}</tr>')
    for row in data["rows"]:
        for metric, value in row["values"].items():
            trials.append(
                shell.cells(
                    [
                        names[row["method"]],
                        labels[metric],
                        str(row["round"] + 1),
                        f"{value:,.3f}",
                        f'<code title="{row["sha256"]}">{row["sha256"][:12]}</code>',
                    ]
                )
            )
    sources = [
        shell.cells([esc(repo), f'<a href="https://github.com/{repo}/tree/{sha}">{sha[:12]}</a>'])
        for repo, sha, _ in meta["sources"].values()
    ]
    scope = "<p>" + t(adapter.SCOPE) + "</p>"
    download = f'<a href="results.json">{t("Download trial records")}</a>'
    cmd = "uv run --frozen --extra browser-engine webstone browser-engine "
    commands = (
        cmd
        + "run --benchmark "
        + adapter.ID
        + " --methods "
        + " ".join(meta["methods"])
        + " --cache ./cache --output ./run\n"
        + cmd
        + "score ./run\n"
        + cmd
        + "report ./run --output ./report\n"
        + cmd
        + "check ./report"
    )
    fills = {
        "home": {
            "lead": f"<p>{esc(meta['cpu'])} · {esc(meta['host'])}</p><p>"
            + t(adapter.GUIDE)
            + "</p>",
            "core-comparison": shell.table(
                [t("Browser"), *labels.values()],
                rows,
                primary_column=1,
                ascending=adapter.DIRECTIONS[next(iter(labels))] == "min",
            ),
            "summary": scope,
            "coverage": "<p>"
            + t(
                "All trials passed automated checks. No independent review. Local execution has no metered API price."
            )
            + "</p>"
            + download,
        },
        "datasets": {
            "definition": scope,
            "inventory": shell.table([t("Source"), t("Revision")], sources, sortable=False),
        },
        "methodology": {
            "protocol": "<p>"
            + t(adapter.PROTOCOL)
            + "</p><p>"
            + t(
                "Fresh processes run one at a time in rotating order. Warmups are excluded. CPU and peak RSS cover the browser tree during the crawl, sampled about every 10 ms. Shared pages can count more than once."
            )
            + "</p>",
            "notes": shell.table(
                [t("Browser"), t("Metric"), t("Observations"), t("Mean"), "P50", "P95"],
                stats,
                sortable=False,
            ),
        },
        "results": {
            "lead": download,
            "inventory": shell.table(
                [t("Browser"), t("Metric"), t("Round"), t("Results"), "SHA-256"],
                trials,
                sortable=False,
            ),
        },
        "reproduce": {
            "commands": "<pre>"
            + esc(
                "uv run --frozen python -m harness.browser_engine.example --output ./run"
                if meta.get("synthetic")
                else commands
            )
            + "</pre>",
            "notes": '<a href="https://github.com/lexmount/webstone/tree/main/examples/browser_engine">Webstone · Browser Engine</a>',
        },
    }
    for page in PAGES:
        heading = adapter.NAME if page.key == "home" else t(page.title)
        if meta.get("synthetic"):
            heading = t("Synthetic example") + " · " + heading
        yield (
            prefix + page.route,
            shell.page(
                lang=lang,
                base=None,
                title=heading,
                heading=heading,
                style=STYLE
                + shell.TABLE_STYLE
                + "pre{white-space:pre-wrap;overflow-wrap:anywhere}.scroll table{table-layout:auto;width:max-content;min-width:100%}td,th{white-space:nowrap}td:first-child{white-space:normal;max-width:165px;overflow-wrap:anywhere}",
                shell_css=False,
                script=shell.TABLE_SCRIPT,
                header=shell.header(
                    language=lang,
                    brand="Browser Engine",
                    home=prefix + "index.html",
                    current=prefix + page.route,
                    links=[(prefix + p.route, t(p.title)) for p in PAGES],
                    switch=(("" if prefix else "zh-") + page.route, "en" if prefix else "zh"),
                ),
                eyebrow="Webstone",
                notice="",
                role=page.role,
                body=compose(page.role, fills[page.key]),
                dialog="",
            ),
        )


def build(run, root):
    data = saved(run)
    root.mkdir(parents=True)
    write_json(root / "results.json", data)
    for lang in ("en", "zh"):
        for path, html in pages(data, lang):
            (root / path).write_text(html)
    write_json(
        root / "report-manifest.json",
        dict(
            template=TEMPLATE.record("local"),
            files={f.name: file_sha256(f) for f in root.iterdir()},
        ),
    )
    return check(root)


def check(root):
    def identity(root):
        manifest = read_json(root / "report-manifest.json")
        data = read_json(root / "results.json")
        adapter = BENCHMARKS.get(data["plan"]["benchmark"])
        expected = {"results.json": file_sha256(root / "results.json")}
        methods = data["plan"]["methods"]
        expected_trials = [
            (m, t, r) for job in plan(adapter, methods) for m, t, r, _ in [job.payload] if r >= 0
        ]
        if [(row["method"], row["task"], row["round"]) for row in data["rows"]] != expected_trials:
            raise ValueError("Missing or duplicate trials")
        if set(data["scores"]) != set(methods) or not methods or len(set(methods)) != len(methods):
            raise ValueError("Invalid participants")
        for m in methods:
            for k, (_, _, count) in adapter.METRICS.items():
                values = {
                    r["round"]: r["values"][k]
                    for r in data["rows"]
                    if r["method"] == m and k in r["values"]
                }
                if (
                    set(values) != set(range(count))
                    or median(values.values()) != data["scores"][m][k]
                ):
                    raise ValueError("Invalid trial aggregate")
        for lang in ("en", "zh"):
            for page, (path, html) in zip(PAGES, pages(data, lang), strict=True):
                if (root / path).read_text() != html:
                    raise ValueError("Report differs from measured trials: " + path)
                check_page(BeautifulSoup(html, "html.parser"), page)
                expected[path] = file_sha256(root / path)
        if manifest != dict(template=TEMPLATE.record("local"), files=expected) or {
            p.name for p in root.iterdir()
        } != set(expected) | {"report-manifest.json"}:
            raise ValueError("Report inventory mismatch")

    return validate_release(root, ReleaseRules(identity=identity, languages=None))
