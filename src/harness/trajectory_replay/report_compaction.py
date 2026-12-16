"""Compact generated replay detail files into query-addressed static bundles."""

# ruff: noqa: E501

from __future__ import annotations

import gzip
import html
import json
import posixpath
import re
import shutil
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from harness.reporting.visual import browser_executable, local_page, local_report_server

ASSETS = Path(__file__).with_name("assets")
SHARD_COUNT = 16
PREVIEW_MAX_NODES = 100_000


def _task_id(value: str) -> int:
    match = re.search(r"(?:^|-)(\d+)$", value)
    if match is None:
        raise ValueError(f"compact route has no task id: {value}")
    return int(match.group(1))


def _rewrite_links(text: str, *, detail_kind: str | None = None,
                   source_route: str = 'index.html', target_route: str = 'index.html') -> str:
    def rewrite(match):
        name, raw = match[1], html.unescape(match[2])
        url = urlsplit(raw)
        if url.scheme or url.netloc or not url.path or raw.startswith('/'):
            return match[0]
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source_route), url.path))
        target = resolved
        query = parse_qsl(url.query, keep_blank_values=True)
        route = re.fullmatch(r'((?:en/)?)task/(\d+)[.]html', resolved)
        result = re.fullmatch(r'((?:en/)?)result/([A-Za-z0-9_.-]+)[.]html', resolved)
        evidence = re.fullmatch(r'data/evidence/([A-Za-z0-9_.-]+)[.]json', resolved)
        if route or result:
            item = route or result
            target = item[1] + ('task.html' if route else 'result.html')
            query.insert(0, ('id' if route else 'key', item[2]))
        elif evidence:
            target = ('en/' if source_route.startswith('en/') else '') + 'evidence-raw.html'
            query.insert(0, ('key', evidence[1]))
        relative = posixpath.relpath(target, posixpath.dirname(target_route) or '.')
        return name + '="' + html.escape(urlunsplit(('', '', relative, urlencode(query), url.fragment)), quote=True) + '"'
    return re.sub(r'\b(href|src)="([^"]*)"', rewrite, text).replace(
        '>下载净化 JSON<', '>查看净化 JSON<').replace('>Download sanitized JSON<', '>Inspect sanitized JSON<')


def _script(name: str, *, compressed_json: bool = False, **values: object) -> str:
    values.update(JSON_SUFFIX="json.gz" if compressed_json else "json",
                  READ_JSON=("new Response(response.body.pipeThrough(new DecompressionStream('gzip'))).json()"
                             if compressed_json else "response.json()"))
    source = (ASSETS / name).read_text(encoding="utf-8").replace("__SHARD_COUNT__", str(SHARD_COUNT))
    for placeholder, value in values.items():
        source = source.replace(f"__{placeholder}__", str(value))
    return source


def _loader(kind: str, lang: str = "zh", *, fixed_key: str | None = None,
            compressed_json: bool = False) -> str:
    loading = "Loading detail…" if lang == "en" else "正在读取详情…"
    error = "Unable to read detail: " if lang == "en" else "详情读取失败："
    script = _script("compact-detail-loader.js", compressed_json=compressed_json, ROUTE_PARAMETER="id" if kind == "task" else "key",
                     ROUTE_KIND=kind, ERROR_PREFIX=error, FIXED_KEY=json.dumps(fixed_key))
    return f'''<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{"Replay detail" if lang == "en" else "轨迹重放详情"}</title></head><body><main><p>{loading}</p></main><script>
{script}</script></body></html>'''


def _raw_evidence_loader(lang: str = "zh", *, compressed_json: bool = False) -> str:
    title = "Sanitized evidence JSON" if lang == "en" else "单结果净化 JSON"
    back = "Back to result" if lang == "en" else "返回结果"
    loading = "Loading…" if lang == "en" else "正在读取…"
    error = "Unable to read evidence: " if lang == "en" else "证据读取失败："
    script = _script("compact-evidence-loader.js", compressed_json=compressed_json, DATA_PREFIX="../" if lang == "en" else "", ERROR_PREFIX=error)
    return f'''<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title><style>body{{margin:0;background:#071722;color:#e6edf3;font:14px/1.6 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}}main{{max-width:1180px;margin:auto;padding:24px}}a{{color:#86b7ff}}pre{{white-space:pre-wrap;overflow-wrap:anywhere}}</style></head><body><main><p><a href="javascript:history.back()">{back}</a></p><h1>{title}</h1><pre>{loading}</pre></main><script>
{script}</script></body></html>'''



def _large_top_level_pages(source: Path, prefix: str) -> dict[str, str]:
    """Keep large HTML trees below the host preparation budget without dropping rows."""
    pages = {}
    for path in (source / prefix).glob("*.html"):
        html = path.read_text(encoding="utf-8")
        if sum(1 for _ in BeautifulSoup(html, "html.parser").descendants) > PREVIEW_MAX_NODES:
            pages[path.stem] = _rewrite_links(
                html, source_route=prefix + path.name, target_route=prefix + path.name,
            )
    return pages

def _bundle_path(path: Path, compressed_json: bool) -> Path:
    return path.with_suffix(path.suffix + ".gz") if compressed_json else path


def _write_bundle(path: Path, value: object, compressed_json: bool) -> None:
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    _bundle_path(path, compressed_json).write_bytes(
        gzip.compress(payload, mtime=0) if compressed_json else payload
    )


def _read_bundle(path: Path, compressed_json: bool) -> dict:
    if _bundle_path(path, not compressed_json).exists():
        raise ValueError("compact JSON bundle uses an undeclared representation")
    payload = _bundle_path(path, compressed_json).read_bytes()
    return json.loads(gzip.decompress(payload) if compressed_json else payload)


def compact_report(source: Path, destination: Path, *, compressed_json: bool = False) -> dict[str, int]:
    if destination.exists():
        raise FileExistsError(destination)
    destination.mkdir(parents=True)
    manifest = json.loads((source / 'report-manifest.json').read_text(encoding='utf-8'))
    languages = manifest.get('languages') or ['zh']
    prefixes = ['' if language == 'zh' else language + '/' for language in languages]
    for path in source.rglob('*'):
        if not path.is_file():
            continue
        relative = path.relative_to(source).as_posix()
        if any(relative.startswith(prefix + kind + '/') for prefix in prefixes for kind in ('task', 'result')):
            continue
        if relative.startswith(('data/trajectory/', 'data/evidence/')):
            continue
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix == '.html':
            target.write_text(_rewrite_links(path.read_text(encoding='utf-8'), source_route=relative, target_route=relative), encoding='utf-8')
        else:
            shutil.copy2(path, target)
    for prefix in prefixes:
        language = 'en' if prefix else 'zh'
        root = destination / prefix
        pages = root / 'pages'
        pages.mkdir()
        for kind in ('task', 'result'):
            buckets = [{} for _ in range(SHARD_COUNT)]
            for path in sorted((source / prefix / kind).glob('*.html')):
                key = path.stem
                buckets[_task_id(key) % SHARD_COUNT][key] = _rewrite_links(
                    path.read_text(encoding='utf-8'), source_route=path.relative_to(source).as_posix(),
                    target_route=prefix + kind + '.html')
            for index, rows in enumerate(buckets):
                _write_bundle(pages / f'{kind}-{index:02d}.json', rows, compressed_json)
            (root / f'{kind}.html').write_text(_loader(kind, language, compressed_json=compressed_json), encoding='utf-8')
        (root / 'evidence-raw.html').write_text(_raw_evidence_loader(language, compressed_json=compressed_json), encoding='utf-8')
        large_pages = _large_top_level_pages(source, prefix)
        if large_pages:
            _write_bundle(pages / "page-00.json", large_pages, compressed_json)
            for name in large_pages:
                (root / f"{name}.html").write_text(
                    _loader("page", language, fixed_key=name, compressed_json=compressed_json), encoding="utf-8",
                )
    (destination / 'data').mkdir(exist_ok=True)
    for kind in ('trajectory', 'evidence'):
        shards = [{} for _ in range(SHARD_COUNT)]
        for path in sorted((source / f'data/{kind}').glob('*.json')):
            shards[_task_id(path.stem) % SHARD_COUNT][path.stem] = json.loads(path.read_text(encoding='utf-8'))
        for index, rows in enumerate(shards):
            _write_bundle(destination / f'data/{kind}-{index:02d}.json', rows, compressed_json)
    app = destination / 'assets/app.js'
    app.write_text(_script('compact-data-fetch-adapter.js', compressed_json=compressed_json) + app.read_text(encoding='utf-8'), encoding='utf-8')
    if compressed_json:
        manifest["compact_json_compression"] = "gzip"
        (destination / "report-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return {'files': sum(path.is_file() for path in destination.rglob('*')),
            'task_routes': len(list((source / 'task').glob('*.html'))),
            'result_routes': len(list((source / 'result').glob('*.html')))}


def validate_compact_report(report: Path, *, max_files: int, source: Path | None = None) -> dict[str, int]:
    files = [path for path in report.rglob('*') if path.is_file()]
    if not files or len(files) > max_files:
        raise ValueError(f'compact report file count is outside 1..{max_files}: {len(files)}')
    for path in files:
        if path.suffix == ".html" and sum(
            1 for _ in BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser").descendants
        ) > PREVIEW_MAX_NODES:
            raise ValueError("compact HTML exceeds the host preview node budget")
    manifest = json.loads((report / 'report-manifest.json').read_text(encoding='utf-8'))
    if manifest.get("compact_json_compression") not in (None, "gzip"):
        raise ValueError("unsupported compact JSON compression")
    compressed_json = manifest.get("compact_json_compression") == "gzip"
    prefixes = ['' if lang == 'zh' else lang + '/' for lang in manifest.get('languages') or ['zh']]
    for prefix in prefixes:
        for kind, field in [('task', 'task_count'), ('result', 'logical_results')]:
            root = report / prefix
            if not (root / f'{kind}.html').is_file() or not (root / 'evidence-raw.html').is_file():
                raise ValueError('compact report route bundles are incomplete')
            values = {}
            for index in range(SHARD_COUNT):
                path = root / f'pages/{kind}-{index:02d}.json'
                if not _bundle_path(path, compressed_json).is_file():
                    raise ValueError('compact report route bundles are incomplete')
                bucket = _read_bundle(path, compressed_json)
                if values.keys() & bucket.keys():
                    raise ValueError('duplicate compact logical route')
                values.update(bucket)
            if len(values) != manifest[field]:
                raise ValueError('compact report route coverage differs from its manifest')
            if source is not None:
                expected = {p.stem: _rewrite_links(p.read_text(encoding='utf-8'), source_route=p.relative_to(source).as_posix(),
                            target_route=prefix + kind + '.html') for p in (source / prefix / kind).glob('*.html')}
                if values != expected:
                    raise ValueError('compact report pages differ from validated source')
        large_bundle = report / prefix / "pages/page-00.json"
        large_pages = _read_bundle(large_bundle, compressed_json) if _bundle_path(large_bundle, compressed_json).exists() else {}
        if source is not None and large_pages != _large_top_level_pages(source, prefix):
            raise ValueError("compact top-level pages differ from validated source")
        for name in large_pages:
            language = "en" if prefix else "zh"
            if (report / prefix / f"{name}.html").read_text(encoding="utf-8") != _loader(
                "page", language, fixed_key=name, compressed_json=compressed_json,
            ):
                raise ValueError("compact top-level loader differs from validated route")
    for kind in ('trajectory', 'evidence'):
        values = {}
        for index in range(SHARD_COUNT):
            path = report / f'data/{kind}-{index:02d}.json'
            if not _bundle_path(path, compressed_json).is_file():
                raise ValueError('compact evidence bundles are incomplete')
            bucket = _read_bundle(path, compressed_json)
            if values.keys() & bucket.keys():
                raise ValueError('duplicate compact evidence key')
            values.update(bucket)
        if source is not None:
            expected = {p.stem: json.loads(p.read_text(encoding='utf-8')) for p in (source / f'data/{kind}').glob('*.json')}
            if values != expected:
                raise ValueError('compact evidence differs from validated source')
    return {'files': len(files), 'task_routes': manifest['task_count'], 'result_routes': manifest['logical_results']}


def check_compact_navigation(report: Path, *, single_process: bool = False) -> None:
    """Exercise the exported query routes and evidence, in every saved language."""
    from playwright.sync_api import sync_playwright


    manifest = json.loads((report / 'report-manifest.json').read_text(encoding='utf-8'))
    compressed_json = manifest.get("compact_json_compression") == "gzip"
    rows = json.loads((report / 'data/results.json').read_text(encoding='utf-8'))
    samples = [next((row for row in rows if (row['status'] == 'pass') == passed), None)
               for passed in (True, False)]
    with local_report_server(report) as origin, sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=browser_executable(), headless=True,
            args=["--single-process", "--in-process-gpu"] if single_process else [],
        )
        context = browser.new_context() if single_process else None
        try:
            for language in manifest.get('languages') or ['zh']:
                prefix = '' if language == 'zh' else language + '/'
                page = local_page(browser, origin, context=context)
                bundle = report / prefix / "pages/page-00.json"
                for name in _read_bundle(bundle, compressed_json) if _bundle_path(bundle, compressed_json).exists() else []:
                    page.goto(f"{origin}/{prefix}{name}.html")
                    page.locator("h1").wait_for()
                    if page.locator("[data-results]").count():
                        page.locator('[data-results-ready="true"]').wait_for()
                for row in samples:
                    if row is None:
                        continue
                    page.goto(f"{origin}/{prefix}result.html?key={row['key']}")
                    page.locator('header.shell-top, header.top, body > nav').first.wait_for()
                    if page.locator('html').get_attribute('lang') != language:
                        raise ValueError('compact result language differs')
                    step = page.locator('button[data-open-step]').first
                    if step.count():
                        step.click()
                        page.locator('#step-dialog[open]').wait_for()
                        page.wait_for_function("() => document.querySelector('[data-step-planned]')?.textContent.includes('action')")
                        page.keyboard.press('Escape')
                    page.goto(f"{origin}/{prefix}evidence-raw.html?key={row['key']}")
                    page.wait_for_function("() => document.querySelector('pre')?.textContent.trim().startsWith('{')")
                    observed = json.loads(page.locator('pre').inner_text())
                    expected = _read_bundle(report / f"data/evidence-{int(row['task_id']) % SHARD_COUNT:02d}.json", compressed_json)[row['key']]
                    if observed != expected:
                        raise ValueError('compact served evidence differs from its bound payload')
                    page.goto(f"{origin}/{prefix}task.html?id={row['task_id']}")
                    page.locator('header.shell-top, header.top, body > nav').first.wait_for()
                    page.locator('a[href*="result.html?key="]').first.click()
                    page.locator('header.shell-top, header.top, body > nav').first.wait_for()
                    page.locator('nav a[href*="index.html"]').first.click()
                    page.locator('header.shell-top, header.top, body > nav').first.wait_for()
                page.close()
        finally:
            browser.close()
