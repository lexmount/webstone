"""Public release boundaries for the native workload suite."""

import pytest
from bs4 import BeautifulSoup
from PIL import Image

from harness.browser_engine import blood
from harness.browser_engine.example import example
from harness.browser_engine.export import export
from harness.browser_engine.native import verify_png
from harness.browser_engine.pipeline import plan, saved
from harness.browser_engine.report import build, check
from harness.record_io import file_sha256, read_json, write_json


@pytest.fixture(scope="module")
def fixture(tmp_path_factory):
    path = tmp_path_factory.mktemp("engine") / "run"
    example(path)
    return path


def test_rounds_rotate_fresh_clients():
    order = [j.payload[0] for j in plan(blood, ["a", "b", "c"]) if j.payload[1] == "crawl"]
    assert order == list("abcbcacab")


def test_demo_requires_every_distinct_visit_and_no_errors():
    log = (
        "".join(f"fetch url={blood.URL}/amiibo/{i}\n" for i in range(933))
        + "Crawler results urls=933"
    )
    assert blood.validate("crawl", log) == {}
    for wrong in (log.replace("/932", "/931"), log + "\nERROR navigation", log.split("\n", 1)[1]):
        with pytest.raises(ValueError):
            blood.validate("crawl", wrong)
    with pytest.raises(ValueError):
        blood.validate("automation", "total runs 99\ntotal duration (ms) 10")


def test_empty_screenshot_is_not_a_fast_pass(tmp_path):
    path = tmp_path / "blank.png"
    Image.new("RGB", (800, 600), "white").save(path)
    with pytest.raises(ValueError):
        verify_png(path, path)


def test_reports_trace_to_trials_and_synthetic_results_stay_local(fixture, tmp_path):
    root = tmp_path / "report"
    build(fixture, root)
    for prefix in ("", "zh-"):
        home = BeautifulSoup(
            (root / (prefix + "index.html")).read_text(encoding="utf-8"), "html.parser"
        )
        assert len(home.select("td.win")) == 6
        assert home.select_one('a[href="results.json"]')
        assert (
            len(
                BeautifulSoup(
                    (root / (prefix + "trials.html")).read_text(encoding="utf-8"), "html.parser"
                ).select("tbody tr")
            )
            == 66
        )
    with pytest.raises(ValueError, match="Synthetic"):
        export(fixture)


@pytest.mark.parametrize(
    "before,after",
    [
        ('class="win"', 'class=""'),
        ('data-value="2"', 'data-value="0"'),
        ('href="results.json"', 'href="lost.json"'),
        ("</main>", '<div data-slot="summary">copy</div></main>'),
    ],
)
def test_rehashed_wrong_report_cannot_ship(fixture, tmp_path, before, after):
    root = tmp_path / "report"
    build(fixture, root)
    path = root / "index.html"
    html = path.read_text(encoding="utf-8")
    assert before in html
    path.write_text(html.replace(before, after, 1), encoding="utf-8")
    manifest = read_json(root / "report-manifest.json")
    manifest["files"][path.name] = file_sha256(path)
    write_json(root / "report-manifest.json", manifest)
    with pytest.raises(ValueError):
        check(root)


def test_scores_fail_closed_when_evidence_changes(fixture, tmp_path):
    import shutil

    root = tmp_path / "run"
    shutil.copytree(fixture, root)
    path = root / "trials/crawl-1-sample.bin"
    path.write_text("ERROR", encoding="utf-8")
    with pytest.raises(ValueError):
        saved(root)
    path.unlink()
    with pytest.raises(ValueError):
        saved(root)
    path.symlink_to(fixture / "trials/crawl-1-sample.bin")
    with pytest.raises(ValueError):
        saved(root)


def test_duplicate_trial_fails_even_with_refreshed_manifest(fixture, tmp_path):
    root = tmp_path / "report"
    build(fixture, root)
    model = read_json(root / "results.json")
    model["rows"].append(model["rows"][0])
    write_json(root / "results.json", model)
    manifest = read_json(root / "report-manifest.json")
    manifest["files"]["results.json"] = file_sha256(root / "results.json")
    write_json(root / "report-manifest.json", manifest)
    with pytest.raises(ValueError, match="duplicate"):
        check(root)


def test_retry_replaces_incomplete_cache(tmp_path):
    import subprocess

    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "demo").write_bytes(b"partial")
    archive = tmp_path / "fixture.tar"
    (tmp_path / "item").write_text("original", encoding="utf-8")
    subprocess.run(["tar", "-cf", archive, "-C", tmp_path, "item"], check=True)
    dest = tmp_path / "demo"
    with pytest.raises(ValueError):
        blood.unpack(cache, dest, archive.as_uri(), "0" * 64)
    assert (cache / "demo").read_bytes() == b"partial"
    blood.unpack(cache, dest, archive.as_uri(), file_sha256(archive))
    assert (dest / "item").read_text(encoding="utf-8") == "original"


def test_report_rejects_extra_observation_even_when_pages_agree(fixture, tmp_path):
    from harness.browser_engine.report import pages

    root = tmp_path / "report"
    build(fixture, root)
    model = read_json(root / "results.json")
    model["rows"][0]["values"]["crawl"] = 42
    write_json(root / "results.json", model)
    for lang in ("en", "zh"):
        for path, html in pages(model, lang):
            (root / path).write_text(html, encoding="utf-8")
    manifest = read_json(root / "report-manifest.json")
    for path in manifest["files"]:
        manifest["files"][path] = file_sha256(root / path)
    write_json(root / "report-manifest.json", manifest)
    with pytest.raises(ValueError, match="Invalid measurement"):
        check(root)


def test_findings_distinguish_medians_from_overlapping_trials():
    names = {"a": "Alpha", "b": "Beta"}
    scores = {
        "a": dict(crawl=1200, rss=20, cpu=3, automation=500),
        "b": dict(crawl=1500, rss=10, cpu=1, automation=300),
    }
    samples = {("a", "crawl"): [1100, 1200, 1600], ("b", "crawl"): [1400, 1500, 1550]}
    lead, note = blood.findings(scores, names, samples, str)
    assert "Alpha" in lead and "3.00 times" in lead
    assert "Beta checked" in note and "slowest" not in note
    samples["a", "crawl"][-1] = 1250
    assert "slowest" in blood.findings(scores, names, samples, str)[1]
    scores["b"]["crawl"] = scores["a"]["crawl"]
    assert "tie" in blood.findings(scores, names, samples, str)[0]


def test_download_replays_offline_and_rejects_rehashed_corruption(fixture, tmp_path):
    from zipfile import ZipFile

    from harness.browser_engine.pipeline import score

    report, audit = tmp_path / "report", tmp_path / "audit"
    build(fixture, report)
    archive = report / "evidence.zip"
    with ZipFile(archive) as bundle:
        bundle.extractall(audit)
    assert score(audit) == read_json(report / "results.json")
    with ZipFile(archive, "w") as bundle:
        for path in audit.rglob("*"):
            if path.is_file() and path.name != "scored.json":
                content = b"wrong" if path.name == "capture-0-sample.png" else path.read_bytes()
                bundle.writestr(str(path.relative_to(audit)), content)
    manifest = read_json(report / "report-manifest.json")
    manifest["files"][archive.name] = file_sha256(archive)
    write_json(report / "report-manifest.json", manifest)
    with pytest.raises(ValueError, match="Evidence hash mismatch"):
        check(report)
