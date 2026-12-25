"""Public evidence remains exact when many results share a hosted case file."""
import json
import gzip
import base64
import tempfile
import unittest
import pytest
from pathlib import Path
from urllib.parse import unquote

from bs4 import BeautifulSoup

from harness.record_io import bytes_sha256
from harness.web_search.delivery import export, verify, transform_page
from harness.web_search.example import example
from harness.web_search.messages import zh_text
from harness.web_search.report import build, main
from harness.web_search.comparison import render_comparison


class DeliveryScenarios(unittest.TestCase):
    def test_paginated_cards_link_to_registered_language_specific_shards(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            example(root)
            build(root / "report", source=root / "fixture", include_english=True)
            profile = json.loads((root / "fixture/profile.json").read_text(encoding="utf-8"))
            rows = [json.loads(line) for line in (root / "fixture/results.jsonl").read_text(encoding="utf-8").splitlines()]
            for prefix, zh in (("", True), ("en/", False)):
                path = root / "report" / prefix / "results.html"
                text = path.read_text(encoding="utf-8").replace("</main>", render_comparison(
                    profile, rows, zh,
                    lambda row, prefix=prefix: prefix + "details/" + row["id"] + ".html"
                ) + "</main>")
                path.write_text(text, encoding="utf-8")
            export(root / "report", root / "delivery")
            index = json.loads((root / "delivery/delivery-index.json").read_text(encoding="utf-8"))
            for prefix in ("", "en/"):
                doc = BeautifulSoup((root / "delivery" / prefix / "results.html").read_text(encoding="utf-8"), "html.parser")
                data = json.loads(doc.select_one("[data-comparison-data]").string)
                self.assertEqual(len(data["cases"]), len(profile["cases"]))
                for case in data["cases"]:
                    self.assertEqual(set(case["outputs"]), {m["id"] for m in profile["methods"]})
                    for result in case["outputs"].values():
                        target = unquote(result["detail"].split("#", 1)[1])
                        self.assertTrue(target.startswith(prefix + "details/"))
                        shard = json.loads(gzip.decompress((root / "delivery" / index["files"][target]).read_bytes()))
                        self.assertEqual(base64.b64decode(shard[target]["base64"]), (root / "report" / target).read_bytes())

    def test_dynamic_comparison_links_retain_language_and_safe_payloads(self):
        for prefix in ("", "en/", "zh/"):
            with self.subTest(prefix=prefix):
                target = prefix + "details/case-provider-r0.html"
                data = {"cases": [{"query": "</script><img src=x>", "outputs": {
                    "a": {"detail": target, "items": []}, "missing": None}}]}
                text = '<html><head></head><body><script type="application/json" data-comparison-data>' + json.dumps(data).replace("<", "\\u003c") + '</script></body></html>'
                doc = BeautifulSoup(transform_page(text), "html.parser")
                actual = json.loads(doc.select_one("[data-comparison-data]").string)
                href = actual["cases"][0]["outputs"]["a"]["detail"]
                self.assertTrue(href.startswith("detail.html#"))
                self.assertEqual(unquote(href.split("#", 1)[1]), target)
                self.assertEqual(actual["cases"][0]["query"], data["cases"][0]["query"])
                self.assertIsNone(actual["cases"][0]["outputs"]["missing"])
                self.assertFalse(doc.find("img"))

    def test_public_export_command_requires_valid_existing_evidence(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            example(root)
            with patch('harness.web_search.delivery.verify', wraps=verify) as checked:
                main(["--output", str(root / "report"), "--export-delivery", str(root / "delivery")])
                checked.assert_called_once_with(root / 'report', root / 'delivery')
            self.assertTrue(verify(root / "report", root / "delivery"))
            proof = root / "incomplete-visual.json"
            proof.write_text(json.dumps({"manifest_sha256": bytes_sha256((root / "report/manifest.json").read_bytes()), "captures": []}), encoding="utf-8")
            with self.assertRaises(ValueError):
                main(["--output", str(root / "report"), "--release-check", str(proof), "--export-delivery", str(root / "unreviewed")])
            self.assertFalse((root / "unreviewed").exists())
            evidence = next((root / "report/calls").glob("*.json"))
            evidence.write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                main(["--output", str(root / "report"), "--export-delivery", str(root / "invalid")])
            self.assertFalse((root / "invalid").exists())

    def test_pages_and_error_responses_roundtrip_and_tampering_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            example(root)
            build(root / "report", source=root / "fixture", include_english=True)
            export(root / "report", root / "delivery")
            self.assertTrue(verify(root / "report", root / "delivery"))
            index = json.loads((root / "delivery/delivery-index.json").read_text(encoding="utf-8"))
            self.assertTrue(any(p.startswith("calls/") for p in index["files"]))
            self.assertTrue(any("en/details/" in p for p in index["files"]))
            self.assertIn("detail.html#", (root / "delivery/results.html").read_text(encoding="utf-8"))
            self.assertIn("const nativeFetch=", (root / "delivery/results.html").read_text(encoding="utf-8"))
            detail = (root / "delivery/detail.html").read_text(encoding="utf-8")
            self.assertIn(zh_text("Download original response"), detail)
            self.assertNotIn("__DOWNLOAD_LABEL_ZH__", detail)
            shard = root / "delivery" / next(iter(index["files"].values()))
            values = json.loads(gzip.decompress(shard.read_bytes()))
            values[next(iter(values))]["base64"] = base64.b64encode(b"changed").decode()
            shard.write_bytes(gzip.compress(json.dumps(values).encode(), mtime=0))
            with self.assertRaises(ValueError):
                verify(root / "report", root / "delivery")


@pytest.mark.parametrize('language', ['en', 'zh'])
def test_separate_language_editions_keep_every_call_and_link_the_counterpart(tmp_path, language):
    example(tmp_path)
    source, destination = tmp_path / 'report', tmp_path / 'delivery'
    build(source, source=tmp_path / 'fixture', include_english=True)
    counterpart = 'https://reports.example.org/s/other-edition'
    export(source, destination, language=language, counterpart_url=counterpart)
    assert verify(source, destination)
    manifest = json.loads((source / 'manifest.json').read_bytes())
    index = json.loads((destination / 'delivery-index.json').read_bytes())
    expected_calls = {item['evidence']['path'] for row in manifest['rows']
                      for item in [row, *row.get('attempts', [])]}
    assert expected_calls <= index['files'].keys()
    details = [path for path in index['files']
               if '/details/' in path or path.startswith('details/')]
    assert len(details) == len(manifest['rows'])
    assert all(path.startswith('en/') == (language == 'en') for path in details)
    route = 'en/index.html' if language == 'en' else 'index.html'
    page = BeautifulSoup((destination / route).read_bytes(), 'html.parser')
    switches = [link for link in page.select('nav a')
                if link.get_text(strip=True) in ('English', '中文')]
    assert switches and all(link['href'] == counterpart for link in switches)
    if language == 'en':
        entry = BeautifulSoup((destination / 'index.html').read_bytes(), 'html.parser')
        assert entry.html['lang'] == 'en'
        assert entry.h1.get_text() == page.h1.get_text()
        assert entry.find('base') is None
        shell = BeautifulSoup((destination / 'detail.html').read_bytes(), 'html.parser')
        assert shell.html['lang'] == 'en'
        assert shell.find('base') is None
    else:
        assert not (destination / 'en').exists()


def test_language_exports_reject_missing_translations_and_unsafe_counterparts(tmp_path):
    example(tmp_path)
    source = tmp_path / 'report'
    invalid = [('fr', 'https://reports.example.org/s/other'),
               ('zh', 'javascript:alert(1)'),
               ('zh', 'https://user:password@reports.example.org/s/other')]
    for language, counterpart in invalid:
        with pytest.raises(ValueError, match='generated language and public HTTPS counterpart'):
            export(source, tmp_path / 'invalid', language=language, counterpart_url=counterpart)
        assert not (tmp_path / 'invalid').exists()


@pytest.mark.parametrize('prefix', ['', 'en/'])
def test_large_comparison_stays_browsable_under_host_html_limit(tmp_path, prefix):
    from playwright.sync_api import sync_playwright
    from harness.reporting.visual import browser_executable, local_report_server

    example(tmp_path)
    source, destination = tmp_path / 'report', tmp_path / 'delivery'
    build(source, source=tmp_path / 'fixture', include_english=True)
    profile = json.loads((tmp_path / 'fixture/profile.json').read_bytes())
    rows = [json.loads(line) for line in (tmp_path / 'fixture/results.jsonl').read_text(encoding='utf-8').splitlines()]
    next(row for row in rows if row['results'])['results'][0]['summary'] = 'Long native summary. ' * 500000
    path = source / prefix / 'results.html'
    path.write_text(path.read_text(encoding='utf-8').replace('</main>', render_comparison(profile, rows, not bool(prefix)) + '</main>'), encoding='utf-8')
    assert path.stat().st_size > 8 * 1024 * 1024
    export(source, destination)
    assert verify(source, destination)
    assert (destination / prefix / 'results.html').stat().st_size < 8 * 1024 * 1024
    doc = BeautifulSoup((destination / prefix / 'results.html').read_bytes(), 'html.parser')
    data_node = doc.select_one('[data-comparison-src]')
    data_file = destination / data_node['data-comparison-src']
    assert len(gzip.decompress(data_file.read_bytes())) > 8 * 1024 * 1024
    assert not data_node.get_text()
    original = data_file.read_bytes()
    with local_report_server(destination) as origin, sync_playwright() as engine:
        browser = engine.chromium.launch(executable_path=browser_executable(), headless=True)
        try:
            page = browser.new_page()
            page.goto(origin + '/' + prefix + 'results.html')
            page.locator('.compare-task').wait_for()
            assert page.locator('.compare-method').count() == 2
            assert page.locator('.compare-method a[href^="detail.html#"]').count() == 2
            data_file.unlink()
            # A returning reader may legitimately retain the immutable data in cache.
            # Exercise the missing-file behavior for a fresh reader instead.
            page.close()
            page = browser.new_page()
            page.goto(origin + '/' + prefix + 'results.html')
            assert page.get_by_role('alert').inner_text() == json.loads(doc.select_one('[data-search-comparison]')['data-labels'])['loadError']
        finally:
            browser.close()
    with pytest.raises(ValueError, match='Comparison data changed'):
        verify(source, destination)
    data_file.write_bytes(original + b' ')
    with pytest.raises(ValueError, match='Comparison data changed'):
        verify(source, destination)


def test_crlf_and_non_utf8_provider_bodies_are_lossless():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        example(root)
        source = root / "report"
        manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
        evidence = source / manifest["rows"][0]["evidence"]["path"]
        for index, raw in enumerate((b'{"message":"busy"}\r\n', b'upstream error: \xff\xfe\r\n')):
            evidence.write_bytes(raw)
            destination = root / ("packed-" + str(index))
            export(source, destination)
            index = json.loads((destination / "delivery-index.json").read_text(encoding="utf-8"))
            virtual = evidence.relative_to(source).as_posix()
            shard = json.loads(gzip.decompress((destination / index["files"][virtual]).read_bytes()))
            assert base64.b64decode(shard[virtual]["base64"]) == raw
            assert verify(source, destination)


def test_delivered_detail_sections_open_the_original_file_before_scrolling(tmp_path):
    prefix = 'en/'
    from harness.web_search.delivery import _delivery_link
    from harness.reporting.visual import browser_executable, local_report_server
    from playwright.sync_api import sync_playwright

    example(tmp_path, comparison=True)
    source, destination = tmp_path / 'report', tmp_path / 'delivery'
    export(source, destination)
    manifest = json.loads((source / 'manifest.json').read_bytes())
    row = next(row for row in manifest['rows'] if row.get('error'))
    target = prefix + 'details/' + row['id'] + '.html#result-logs'
    with local_report_server(destination) as origin, sync_playwright() as engine:
        browser = engine.chromium.launch(executable_path=browser_executable(), headless=True)
        try:
            page = browser.new_page()
            page.goto(origin + '/' + _delivery_link(target))
            page.locator('#result-logs').wait_for()
            assert page.locator('[data-result-summary]').count() == 1
            assert 'Unable to load saved evidence' not in page.locator('body').inner_text()
        finally:
            browser.close()


def test_an_unbuilt_english_edition_is_not_published_as_a_complete_translation(tmp_path):
    example(tmp_path)
    source = tmp_path / 'report'
    assert json.loads((source / 'manifest.json').read_bytes())['languages'] == ['zh']
    with pytest.raises(ValueError, match='generated language'):
        export(source, tmp_path / 'english', language='en', counterpart_url='https://reports.example.org/s/chinese')
    assert not (tmp_path / 'english').exists()


@pytest.mark.parametrize('language', ['en', 'zh'])
def test_restored_result_navigation_opens_the_paired_publication(tmp_path, language):
    from playwright.sync_api import sync_playwright
    from harness.reporting.visual import browser_executable, local_report_server

    example(tmp_path)
    source, destination = tmp_path / 'report', tmp_path / 'delivery'
    build(source, source=tmp_path / 'fixture', include_english=True)
    counterpart = 'https://reports.example.org/s/other-edition'
    export(source, destination, language=language, counterpart_url=counterpart)
    manifest = json.loads((source / 'manifest.json').read_bytes())
    prefix = 'en/' if language == 'en' else ''
    route = prefix + 'details/' + manifest['rows'][0]['id'] + '.html'
    with local_report_server(destination) as origin, sync_playwright() as engine:
        browser = engine.chromium.launch(executable_path=browser_executable(), headless=True)
        try:
            page = browser.new_page()
            page.goto(origin + '/index.html')
            assert page.locator('html').get_attribute('lang').startswith(language)
            page.goto(origin + '/detail.html#' + route)
            page.locator('[data-result-summary]').wait_for()
            label = '中文' if language == 'en' else 'English'
            assert page.locator('nav').get_by_text(label, exact=True).get_attribute('href') == counterpart
        finally:
            browser.close()


def test_delivery_redacts_signed_links_in_pages_and_case_shards(tmp_path):
    source, public = tmp_path / "input", tmp_path / "public"
    source.mkdir()
    link = "https://example.org/article?token=PRIVATE_CANARY&lang=en"
    page = f'<html><head></head><body><main><a href="{link}">Article</a></main></body></html>'
    (source / "index.html").write_text(page, encoding="utf-8")
    call = json.dumps({"url": link, "rank": 2}).encode()
    (source / "call.json").write_bytes(call)
    manifest = {"routes": ["index.html"], "bundle": [{"path": "call.json"}],
                "rows": [{"case_id": "article", "id": "result", "evidence": {"path": "call.json"}}]}
    (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    export(source, public)
    assert (source / "call.json").read_bytes() == call
    assert "PRIVATE_CANARY" not in (public / "index.html").read_text(encoding="utf-8")
    index = json.loads((public / "delivery-index.json").read_bytes())
    shard = json.loads(gzip.decompress((public / index["files"]["call.json"]).read_bytes()))
    raw = base64.b64decode(shard["call.json"]["base64"])
    assert b"PRIVATE_CANARY" not in raw and b"lang=en" in raw and json.loads(raw)["rank"] == 2
    receipt = index["public_views"]["call.json"]
    assert receipt["original_sha256"] == bytes_sha256(call)
    assert receipt["published_sha256"] == bytes_sha256(raw)
    receipt["original_sha256"] = "0" * 64
    (public / "delivery-index.json").write_text(json.dumps(index), encoding="utf-8")
    with pytest.raises(ValueError, match="projection"):
        verify(source, public)
