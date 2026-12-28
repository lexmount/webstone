"""An author should be able to qualify one fixed URL with one visible answer."""
import json

import pytest

from harness.web_fetch import browser_observations as capture


@pytest.mark.parametrize('change', [
    {'final_url': 'https://example.org/#/zh'},
    {'document_language': 'zh'},
    {'content_text': '安装指南'},
    {'status': 'failed'},
    {'http_status': 403},
    {'completion': {'satisfied': False}},
    {},
])
def test_single_reference_across_languages(tmp_path, monkeypatch, change):
    dataset = tmp_path / 'tasks.json'
    task = {'id': 'docs', 'url': 'https://example.org/#/en'}
    dataset.write_text(json.dumps({'cases': [task]}), encoding='utf-8')
    seen = []

    def observe(cases, **options):
        assert options['observation_scope'] == 'visible_page'
        assert cases[0]['url'] == task['url']
        locale = capture.capture_policy(cases[0], 'visible_page').locale
        seen.append(locale)
        row = dict(status='success', http_status=200, final_url=task['url'], document_language='en',
                   content_text='Installation guide', completion={'satisfied': True})
        if locale == 'zh-CN':
            row.update(change)
        return {'docs': row}

    monkeypatch.setattr(capture, 'capture_batch', observe)
    output = tmp_path / 'check.json'
    args = ['--dataset', str(dataset), '--case-ids', 'docs', '--output', str(output),
            '--check-locales', 'en-US', 'zh-CN', '--require-text', 'Installation guide']
    if change:
        with pytest.raises(SystemExit) as error:
            capture.main(args)
        assert error.value.code == 1
    else:
        capture.main(args)
    assert seen == ['en-US', 'zh-CN']
    assert json.loads(output.read_bytes())['consistent'] == (not change)
