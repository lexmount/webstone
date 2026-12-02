"""Browser controls for wide failure inventories and scrolling labels."""

import os
import sys
from pathlib import Path

import pytest

from harness.reporting.visual import browser_executable
from harness.trajectory_replay.failure_matrix import failure_category_matrix


def test_scrolling_failure_types_does_not_pin_body_labels_to_the_top():
    engine = pytest.importorskip('playwright.sync_api')
    try:
        binary = os.environ.get('WEBSTONE_TEST_BROWSER_BINARY') or browser_executable()
    except ValueError:
        pytest.skip('Install Chromium or set WEBSTONE_TEST_BROWSER_BINARY')
    methods = {f'method-{i}': {'label': f'Browser {i}'} for i in range(10)}
    rows = [dict(participant_id=method, task_id=i, status='fail', cause_code=f'cause-{i}',
                 cause_zh=f'分类 {i}', cause_en=f'Category {i}')
            for method in methods for i in range(100)]
    css = Path('src/harness/trajectory_replay/assets/webarena-report.css').read_text(
        encoding='utf-8')
    html = '<style>' + css + '</style>' + failure_category_matrix(methods, rows, 'en')
    with engine.sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=binary, headless=True,
            args=['--single-process'] if sys.platform == 'darwin' else [],
        )
        try:
            page = browser.new_page(viewport={'width': 1440, 'height': 1000})
            page.set_content(html)
            scroller = page.locator('.failure-category-matrix')
            first = scroller.locator('tbody th').first
            before = first.bounding_box()['y']
            scroller.evaluate('(el)=>el.scrollTop=400')
            assert first.bounding_box()['y'] == pytest.approx(before - 400, abs=2)
            header = scroller.locator('thead')
            assert header.bounding_box()['y'] >= scroller.bounding_box()['y'] - 2
        finally:
            browser.close()
