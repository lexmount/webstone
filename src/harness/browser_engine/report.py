"""Shared report roles over the selected benchmark's metric definitions."""

from pathlib import Path

from bs4 import BeautifulSoup

from harness.browser_engine import comparison
from harness.browser_engine.pipeline import (
    BENCHMARKS,
    aggregate,
    plan,
    saved,
    validate_plan,
    validate_values,
)
from harness.record_io import file_sha256, read_json, same_json_record, write_json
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
    short = {k: esc(v["name"]) for k, v in meta["binaries"].items()}
    names = {
        k: short[k] + "<small>" + esc(v["version"]) + "</small>"
        for k, v in meta["binaries"].items()
    }
    labels = {
        k: t(label) + " (" + adapter.DISPLAY[k][0] + ")"
        for k, (label, _, _) in adapter.METRICS.items()
    }
    samples = {}

    def fmt(metric, value):
        return f"{value * adapter.DISPLAY[metric][1]:,.1f}"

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
                fmt(metric, value)
                + f'<i aria-hidden="true"><b style="width:{100 * value / max(s[metric] for s in scores.values()):.4f}%"></b></i>',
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
            samples[key, metric] = values
            d = distribution(values)
            stats.append(
                shell.cells(
                    [
                        names[key],
                        label,
                        str(d["n"]),
                        *(fmt(metric, d[k]) for k in ("mean", "p50", "p95")),
                    ]
                )
            )
        rows.append(f'<tr><td data-sort-text="{short[key]}">{names[key]}</td>{cells}</tr>')
    for row in data["rows"]:
        for metric, value in row["values"].items():
            trials.append(
                shell.cells(
                    [
                        names[row["method"]],
                        labels[metric],
                        str(row["round"] + 1),
                        fmt(metric, value),
                        f'<code title="{row["sha256"]}">{row["sha256"][:12]}</code>',
                    ]
                ).replace("<tr>", f'<tr data-trial="{metric}">', 1)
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
    lead, finding = (
        adapter.findings(scores, short, samples, t)
        if len(scores) > 1 and not meta.get("synthetic")
        else (t(adapter.GUIDE), "")
    )
    platform = esc(meta["host"].split("-arm")[0].replace("macOS-", "macOS "))
    environment = " · ".join(
        [
            esc(meta["cpu"]),
            platform,
            t("{count} trials per browser").format(count=sum(adapter.TASKS.values())),
        ]
    )
    fills = {
        "home": {
            "lead": f'<p class="intro">{lead}</p><small>{environment}</small>',
            "core-comparison": f"<h2>{t('Median results')}</h2><p>{t('Lower is better. Bars compare browsers within each column. Select a heading to sort.')}</p>"
            + shell.table(
                [t("Browser"), *labels.values()],
                rows,
                primary_column=1,
                ascending=adapter.DIRECTIONS[next(iter(labels))] == "min",
            ),
            "summary": (f'<p class="reading">{finding}</p>' if finding else "")
            + comparison.comparisons(adapter, short, samples, t, prefix),
            "coverage": f"<h2>{t('What this test covers')}</h2>"
            + scope
            + "<p>"
            + t(
                "All trials passed automated checks. No independent review. Local execution has no metered API price."
            )
            + "</p>"
            + download,
        },
        "datasets": {
            "definition": scope
            + "".join(
                f"<h3>{t(adapter.METRICS[key][0])}</h3><p>{t(note)}</p>"
                for key, (_, _, note) in adapter.DISPLAY.items()
            ),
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
            "notes": "<p>"
            + t(
                "P50 is the median. P95 uses the nearest rank. With three runs P95 is the largest observation. A single size reading has no distribution."
            )
            + "</p>"
            + shell.table(
                [t("Browser"), t("Metric"), t("Observations"), t("Mean"), "P50", "P95"],
                stats,
                sortable=False,
            ),
        },
        "results": {
            "lead": comparison.trial_filter(labels, t)
            + " · "
            + download
            + "<p>"
            + t(
                "Each crawl produces three readings. The hash identifies the underlying file, so these readings share a hash."
            )
            + "</p>",
            "inventory": shell.table(
                [t("Browser"), t("Metric"), t("Round"), t("Results"), "SHA-256"],
                trials,
                sortable=False,
            ),
        },
        "reproduce": {
            "commands": "<p>"
            + t(
                "For a native run, use an Apple Silicon Mac with uv, Node 24, npm, Go 1.27 and Xcode Command Line Tools. Keep ports 1234 and 19222 free. Run these commands from a Webstone checkout."
            )
            + "</p><pre>"
            + esc(
                "uv run --frozen python -m harness.browser_engine.example --output ./run"
                if meta.get("synthetic")
                else commands
            )
            + "</pre>",
            "notes": '<a href="https://github.com/lexmount/webstone/tree/main/examples/browser_engine">Webstone · Performance &amp; Standards</a>',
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
                style=STYLE + shell.TABLE_STYLE + comparison.STYLE,
                shell_css=False,
                script=shell.TABLE_SCRIPT + "\n" + comparison.SCRIPT,
                header=shell.header(
                    language=lang,
                    brand=t("Performance & Standards"),
                    home=prefix + "index.html",
                    current=prefix + page.route,
                    links=[(prefix + p.route, t(p.title)) for p in PAGES],
                    switch=(("" if prefix else "zh-") + page.route, "en" if prefix else "zh"),
                ),
                eyebrow="Webstone / " + adapter.NAME if page.key != "home" else "Webstone",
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
            (root / path).write_text(html, encoding="utf-8")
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
        adapter = validate_plan(data["plan"])
        expected = {"results.json": file_sha256(root / "results.json")}
        methods = data["plan"]["methods"]
        expected_trials = [
            (m, t, r) for job in plan(adapter, methods) for m, t, r, _ in [job.payload] if r >= 0
        ]
        if [(row["method"], row["task"], row["round"]) for row in data["rows"]] != expected_trials:
            raise ValueError("Missing or duplicate trials")
        for row in data["rows"]:
            validate_values(adapter, row["task"], row["values"])
        if not same_json_record(aggregate(adapter, methods, data["rows"]), data["scores"]):
            raise ValueError("Invalid trial aggregate")
        for lang in ("en", "zh"):
            for page, (path, html) in zip(PAGES, pages(data, lang), strict=True):
                if (root / path).read_text(encoding="utf-8") != html:
                    raise ValueError("Report differs from measured trials: " + path)
                check_page(BeautifulSoup(html, "html.parser"), page)
                expected[path] = file_sha256(root / path)
        if manifest != dict(template=TEMPLATE.record("local"), files=expected) or {
            p.name for p in root.iterdir()
        } != set(expected) | {"report-manifest.json"}:
            raise ValueError("Report inventory mismatch")

    return validate_release(root, ReleaseRules(identity=identity, languages=None))
