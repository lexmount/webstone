import http.server
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.trajectory_replay import webarena_report_visual as _MODULE

_routes = _MODULE._routes
_first_failed_key = _MODULE._first_failed_key


def test_private_preview_fixture_denies_assets_without_version(tmp_path):
    (tmp_path / "index.html").write_text(
        "<html><head></head><body>report</body></html>", encoding="utf-8"
    )
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets/report.css").write_text("body { color: black; }", encoding="utf-8")
    def handler(*args, **kwargs):
        return _MODULE._QuietHandler(
            *args, directory=str(tmp_path), **kwargs
        )
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.preview_errors = []
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    root = f"http://127.0.0.1:{server.server_port}/api/preview/"
    try:
        with urllib.request.urlopen(root + "replay/index.html") as response:
            assert b'<base href="/api/preview/replay~fixture/">' in response.read()
        with pytest.raises(urllib.error.HTTPError) as denied:
            urllib.request.urlopen(root + "replay/assets/report.css")
        assert denied.value.code == 404
        assert server.preview_errors == [(404, "/api/preview/replay/assets/report.css")]
        with urllib.request.urlopen(root + "replay~fixture/assets/report.css") as response:
            assert response.status == 200
        with pytest.raises(urllib.error.HTTPError) as missing:
            urllib.request.urlopen(root + "replay~fixture/assets/missing.css")
        assert missing.value.code == 404
        assert server.preview_errors[-1] == (404, "/api/preview/replay~fixture/assets/missing.css")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_hosted_preview_errors_identify_missing_file_and_version():
    message = _MODULE._hosted_preview_error_message(
        [
            (404, "/api/preview/replay/assets/report.css"),
            (404, "/api/preview/replay~fixture/assets/missing.css"),
        ]
    )
    assert "asset requested without preview version" in message
    assert "missing file on versioned preview" in message
    assert "/api/preview/replay~fixture/assets/missing.css" in message


@pytest.mark.parametrize(
    "route,changed_field,wrong_value",
    [
        ("index.html", "base", "https://example.test/api/preview/replay/"),
        ("result/moli-1.html", "css", "https://example.test/api/preview/assets/report.css"),
        ("result/moli-1.html", "script", "https://example.test/api/preview/assets/app.js"),
        ("result/moli-1.html", "background", "rgba(0, 0, 0, 0)"),
    ],
)
def test_private_preview_gate_rejects_lost_credentials_and_nested_assets(
    route, changed_field, wrong_value
):
    origin = "https://example.test"
    root = origin + "/api/preview/replay~fixture/"
    folder = route.rpartition("/")[0]
    state = {
        "base": root + (folder + "/" if folder else ""),
        "css": root + "assets/report.css",
        "script": root + "assets/app.js",
        "background": "rgb(246, 248, 251)",
    }
    _MODULE._validate_hosted_resource_state(state, origin, route)
    state[changed_field] = wrong_value
    with pytest.raises(ValueError, match="hosted"):
        _MODULE._validate_hosted_resource_state(state, origin, route)


def test_header_contrast_rejects_light_panel_with_dark_theme_ink():
    contrast = _MODULE._contrast_ratio
    assert contrast("rgb(238, 245, 251)", "rgb(238, 243, 248)") < 1.1
    assert contrast("rgb(238, 245, 251)", "rgb(23, 43, 58)") > 4.5
    assert contrast("rgb(0, 0, 0)", "rgb(255, 255, 255)") == 21
    with pytest.raises(ValueError):
        contrast("rgb(0, 0, 0)", "rgba(0, 0, 0, 0)")


def _write_results(tmp_path, results):
    data = tmp_path / "data"
    data.mkdir()
    (data / "results.json").write_text(json.dumps(results), encoding="utf-8")
    (tmp_path / "report-manifest.json").write_text(
        json.dumps({"interpretation": False}), encoding="utf-8"
    )


def test_routes_include_integrated_and_offline_article_in_both_languages(tmp_path):
    _write_results(tmp_path, [{"key": "chromium-1", "status": "pass"}])
    (tmp_path / "report-manifest.json").write_text(
        json.dumps({"interpretation": True}), encoding="utf-8"
    )
    routes = _routes(tmp_path)
    assert {
        "interpretation.html",
        "article.html",
        "en/interpretation.html",
        "en/article.html",
    } <= set(routes)


def test_routes_include_failure_detail_and_evidence(tmp_path) -> None:
    _write_results(
        tmp_path,
        [
            {"key": "chromium-1", "status": "pass"},
            {"key": "moli-1", "status": "fail"},
        ],
    )

    routes = _routes(tmp_path)

    assert "result/moli-1.html" in routes
    assert _first_failed_key(tmp_path) == "moli-1"
    assert "evidence-viewer.html?file=data/evidence/moli-1.json" in routes
    assert "fixes.html" not in routes and "en/fixes.html" not in routes
    assert len(routes) == 14


def test_routes_support_an_all_pass_report(tmp_path) -> None:
    _write_results(tmp_path, [{"key": "chromium-1", "status": "pass"}])

    routes = _routes(tmp_path)

    assert all("result/" not in route and "evidence-viewer" not in route for route in routes)
    assert _first_failed_key(tmp_path) is None
    assert len(routes) == 10

    # Legacy fix details left in the tree are not current routes.
    (tmp_path / "fix").mkdir()
    (tmp_path / "en/fix").mkdir(parents=True)
    (tmp_path / "fix/fixture-fix.html").write_text("fixture", encoding="utf-8")
    (tmp_path / "en/fix/fixture-fix.html").write_text("fixture", encoding="utf-8")
    (tmp_path / "data/fix-log.json").write_text(
        json.dumps({"records": [{"id": "fixture-fix"}]}),
        encoding="utf-8",
    )

    routes = _routes(tmp_path)

    assert "fix/fixture-fix.html" not in routes
    assert "en/fix/fixture-fix.html" not in routes
    assert len(routes) == 10


def test_current_routes_exclude_legacy_diagnostic_overview(tmp_path) -> None:
    _write_results(tmp_path, [{"key": "moli-1", "status": "fail"}])
    for task_id in (108, 29):
        (tmp_path / "diagnostic").mkdir(exist_ok=True)
        (tmp_path / "en/diagnostic").mkdir(parents=True, exist_ok=True)
        (tmp_path / "diagnostic" / f"{task_id}.html").write_text("fixture", encoding="utf-8")
        (tmp_path / "en/diagnostic" / f"{task_id}.html").write_text("fixture", encoding="utf-8")
    (tmp_path / "diagnostics.html").write_text("fixture", encoding="utf-8")
    (tmp_path / "en/diagnostics.html").write_text("fixture", encoding="utf-8")
    (tmp_path / "data/diagnostic-closure.json").write_text(
        json.dumps(
            {
                "entries": [
                    {"task_id": 108, "generation": "current_b96"},
                    {"task_id": 29, "generation": "inherited_mixed_build"},
                ]
            }
        ),
        encoding="utf-8",
    )
    routes = _routes(tmp_path)
    assert "diagnostics.html" not in routes and "en/diagnostics.html" not in routes
    for task_id in (108, 29):
        assert f"diagnostic/{task_id}.html" not in routes
        assert f"en/diagnostic/{task_id}.html" not in routes


def test_chinese_visual_matrix_includes_english_notice(tmp_path):
    _write_results(tmp_path, [])
    (tmp_path / "report-manifest.json").write_text('{"languages":["zh"]}', encoding="utf-8")
    assert "en/index.html" in _routes(tmp_path)


@pytest.mark.parametrize(
    "damage",
    [
        "none",
        "missing-state",
        "wrong-theme",
        "viewer-error",
        "missing-topology-field",
        "low-contrast",
        "source",
        "browser",
    ],
)
def test_current_replay_receipt_binds_full_visual_scope(tmp_path, monkeypatch, damage):
    from harness.reporting.visual import checker_paths, file_sha256, keep_sources

    report = tmp_path / "report"
    report.mkdir()
    _write_results(report, [])
    (report / "report-manifest.json").write_text('{"languages":["zh"]}', encoding="utf-8")
    routes = [
        "index.html",
        "dataset.html",
        "results.html",
        "environment.html",
        "review.html",
        "en/index.html",
    ]
    for route in routes:
        path = report / route
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("<html>fixture</html>", encoding="utf-8")
    binary = tmp_path / "browser"
    binary.write_text("synthetic binary", encoding="utf-8")
    monkeypatch.setenv("BROWSER_USE_VISUAL_BROWSER", str(binary))
    receipt = tmp_path / "visual.json"
    value = {
        "schema": "lex_webarena_replay_visual_qa/4",
        "report_tree_sha256": _MODULE._tree_sha256(report),
        "checker_sources": keep_sources(receipt, checker_paths(Path(_MODULE.__file__))),
        "browser_executable": str(binary),
        "browser_sha256": file_sha256(binary),
        "route_classes": 6,
        "states_checked": 24,
        "failures": [],
        "states": [
            {
                "route": route,
                "width": width,
                "height": height,
                "theme": theme,
                "overflow": 0,
                "clipped": [],
                "tiny": [],
                "low_contrast_headers": [],
                "viewerError": False,
                "topologyMissing": False,
                "rawMermaid": False,
            }
            for route in routes
            for width, height in ((1440, 1000), (390, 844))
            for theme in ("light", "dark")
        ],
    }
    if damage == "missing-state":
        value["states"].pop()
    elif damage == "wrong-theme":
        value["states"][0]["theme"] = "unmeasured"
    elif damage == "viewer-error":
        value["states"][0]["viewerError"] = True
    elif damage == "missing-topology-field":
        del value["states"][0]["topologyMissing"]
    elif damage == "low-contrast":
        value["states"][0]["low_contrast_headers"] = [["white", "white"]]
    elif damage == "source":
        value["checker_sources"]["visual.py"] = "0" * 64
    elif damage == "browser":
        binary.write_text("changed binary", encoding="utf-8")
    receipt.write_text(json.dumps(value), encoding="utf-8")
    assert _MODULE.receipt_is_current(report, receipt) is (damage == "none")


@pytest.mark.parametrize("enabled", [False, True])
def test_visual_cli_selects_browser_process_mode(monkeypatch, tmp_path, enabled):
    import sys
    report, receipt = tmp_path / "report", tmp_path / "visual.json"
    calls = []
    monkeypatch.setattr(_MODULE, "check", lambda root, proof, *, single_process=False:
                        calls.append((root, proof, single_process)))
    argv = ["visual", str(report), "--receipt", str(receipt)]
    if enabled:
        argv.append("--single-process")
    monkeypatch.setattr(sys, "argv", argv)
    _MODULE.main()
    assert calls == [(report, receipt, enabled)]


def test_interpretation_keeps_current_language_when_switch_links_to_same_page(tmp_path):
    import os
    binary = os.environ.get("BROWSER_USE_VISUAL_BROWSER")
    if not binary:
        pytest.skip("Set BROWSER_USE_VISUAL_BROWSER for live report controls")
    from playwright.sync_api import sync_playwright

    start = tmp_path / "result.html"
    article = tmp_path / "interpretation.html"
    nav = '<nav><a hreflang="en" href="en/interpretation.html">English</a>'
    start.write_text(nav + '<a href="interpretation.html">报告解读</a></nav>', encoding="utf-8")
    article.write_text(nav + '<a href="interpretation.html" aria-current="page">报告解读</a>'
                       '</nav><main><h1>报告解读</h1></main>', encoding="utf-8")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=binary, headless=True)
        try:
            page = browser.new_page()
            page.set_default_timeout(3000)
            page.goto(start.as_uri())
            _MODULE._check_interpretation_navigation(page, article.as_uri())
        finally:
            browser.close()


@pytest.mark.parametrize("broken_filter", [False, True])
def test_live_comparison_gate_rejects_incorrect_visible_tasks(broken_filter):
    import os
    binary = os.environ.get("BROWSER_USE_VISUAL_BROWSER")
    if not binary:
        pytest.skip("Set BROWSER_USE_VISUAL_BROWSER for live report controls")
    from playwright.sync_api import sync_playwright

    from harness.reporting import explorer
    labels = explorer.Labels(
        title="Comparison", description="Recorded outcomes", task="Task", baseline="Baseline",
        compare="Compare", relation="Relation", any="All",
        relations={name: name for name in explorer.RELATIONS},
    )
    methods = ["a", "b", "c"]
    cases = {1: "ppf", 2: "fpp", 3: "ppp", 4: "fff"}
    results, tasks = [], []
    for task_id, states in cases.items():
        outcomes = {}
        for method, state in zip(methods, states, strict=True):
            status = "pass" if state == "p" else "fail"
            results.append({"participant_id": method, "task_id": task_id, "status": status})
            outcomes[method] = explorer.Outcome(status, status)
        tasks.append(explorer.Task(cell=str(task_id), search=str(task_id), outcomes=outcomes))
    body = explorer.same_task_explorer(
        "comparison", [explorer.Participant(key, key) for key in methods], tasks,
        baseline="a", labels=labels,
    )
    script = explorer.SCRIPT
    if broken_filter:
        script = script.replace("all_pass:states.length>0&&states.every(s=>s==='pass')",
                                "all_pass:true")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=binary, args=["--single-process", "--in-process-gpu"], headless=True,
        )
        try:
            page = browser.new_page()
            page.set_content("<!doctype html><html><body>" + body +
                             "<script>" + script + "</script></body></html>")
            if broken_filter:
                with pytest.raises(ValueError, match="Result comparison mismatch"):
                    _MODULE._check_result_comparison(page, results)
            else:
                _MODULE._check_result_comparison(page, results)
        finally:
            browser.close()


@pytest.mark.parametrize("mode", ["minimum", "mismatch"])
def test_comparison_validation_survives_optimized_python(mode):
    import subprocess
    import sys
    code = '''
from harness.trajectory_replay.webarena_report_visual import _check_result_comparison
class Locator:
    def __init__(self, selector=""):
        self.selector = selector
    def locator(self, selector):
        return Locator(selector)
    def select_option(self, value):
        pass
    def evaluate_all(self, script):
        if self.selector == "option":
            return METHODS
        if "input:checked" in self.selector:
            return ["b"]
        return [99]
try:
    _check_result_comparison(Locator(), [
        {"task_id": 1, "participant_id": "a", "status": "pass"},
        {"task_id": 1, "participant_id": "b", "status": "pass"},
    ])
except ValueError:
    pass
else:
    raise RuntimeError("Invalid comparison was accepted with optimization")
'''
    methods = ["a"] if mode == "minimum" else ["a", "b"]
    result = subprocess.run([sys.executable, "-O", "-c", f"METHODS = {methods!r}\n" + code],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
