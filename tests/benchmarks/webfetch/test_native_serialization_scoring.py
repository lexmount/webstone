"""Synthetic controls for native serialization; no provider calls or saved answers."""
from copy import deepcopy

import pytest

from lexbench_webfetch.body_coverage import body_requirements
from lexbench_webfetch.metrics import task_passed
from lexbench_webfetch.scoring import score_attempt
from lexbench_webfetch.stable_tasks import source_record_hash


def scoring_controls():
    def row(name, artifact, expected, case, cause, category='format-normalization'):
        return dict(id='native-serialization-' + name, artifact=artifact, ok=True,
                    expected_task_pass=expected, case={'url': 'https://example.test/',
                    'task_kind': 'body', 'min_content_chars': 1, **deepcopy(case)},
                    category=category, root_cause=cause,
                    failure_mode='false-negative' if expected else 'false-positive')

    prose = {'acceptance_contract': {'version': 1, 'schema': 'body_text',
        'minimum_records': 0, 'stable_text_role': 'required', 'stable_text_anchors': [
            {'id': 'credit-heading', 'alternatives': ['Alice Example Science Review A New Finding']}]}}
    credit_heading = 'Alice Example *Science Review*\n\n## **A New Finding**\n\nIndependent example prose.'
    cause = 'Inline HTML must not prevent Markdown heading normalization; literal heading markers and hidden words cannot supply an equivalent prose anchor.'
    for name, text, expected in [
        ('prose-heading-markdown', credit_heading, True),
        ('prose-heading-empty-span', credit_heading + '\n<span id="end"></span>', True),
        ('prose-heading-visible-span', credit_heading + '\n<span>End</span>', True),
        ('prose-heading-missing-words', credit_heading.replace('New Finding', 'Different Result') + '\n<span id="end"></span>', False),
        ('prose-heading-hidden-words', 'Alice Example *Science Review*\n\n## <span hidden>A New Finding</span>', False),
        ('prose-heading-fenced-literal', 'Alice Example *Science Review*\n\n```text\n## A New Finding\n```\n<span id="end"></span>', False),
        ('prose-heading-escaped-literal', 'Alice Example *Science Review*\n\n\\#\\# A New Finding\n<span id="end"></span>', False),
        ('prose-heading-html-literal', 'Alice Example *Science Review*\n\n<pre>\n## A New Finding\n</pre>\n<span id="end"></span>', False),
    ]:
        yield row(name, text, expected, prose, cause)
    scoped_prose = deepcopy(prose)
    scoped_prose['acceptance_contract']['text_exclusions'] = {'html_selectors': ['aside']}
    yield row('prose-heading-excluded-aside', credit_heading + '\n<aside>Extra material</aside>', True, scoped_prose, cause)
    yield row('prose-heading-only-in-excluded-aside', 'Alice Example *Science Review*\n\n<aside>\n## A New Finding\n</aside>', False, scoped_prose, cause)

    table = {'acceptance_contract': {'version': 1, 'schema': 'table_row',
        'minimum_records': 2, 'record_identity_fields': ['name'],
        'table_columns': [{'name': 'name', 'label': 'Name', 'type': 'text'},
                          {'name': 'count', 'label': 'Count', 'type': 'integer'}],
        'table_scope': {'root_selector': 'table', 'root_index': 0, 'row_selector': 'tr',
            'cell_selector': 'td', 'start_pattern': r'(?=^\s*\|?\s*Name(?:\s|\|))',
            'end_pattern': r'^\s*#{1,6}\s', 'plain_row_pattern': r'(?P<name>[^\t\n]+)\t(?P<count>\d+)',
            'markdown_table_limit': 1}, 'stable_text_anchors': []}}
    md = '| Name | Count |\n| --- | --- |\n| Alpha | 7 |\n| Beta | 8 |\n'
    html = '<table><tr><td>Alpha</td><td>7</td></tr><tr><td>Beta</td><td>8</td></tr></table>'
    empty = '<table><tr><td colspan="2">No records</td></tr></table>'
    cause = 'A declared first table retains document order across Markdown and HTML; later examples cannot replace it.'
    for name, artifact, expected in [
        ('first-markdown-table', 'Intro\n' + md + '\n' + empty, True),
        ('first-html-table', html + '\n' + md, True),
        ('wrong-first-markdown-table', 'Intro\n' + md.replace('Name', 'Other') + '\n' + html, False),
        ('incomplete-first-markdown-table', 'Intro\n' + md.replace('Beta | 8', 'Beta |') + '\n' + html, False),
        ('wrong-first-html-table', 'Intro\n' + empty + '\n' + md, False),
        ('fenced-example-before-table', 'Example:\n```markdown\n' + md + '```\n' + html, True),
        ('fenced-example-before-wrong-table', 'Example:\n```markdown\n' + md + '```\n' + empty, False),
    ]:
        yield row(name, artifact, expected, table, cause, 'structured-extraction')

    headings = {'document_structure': {'version': 1,
        'headings': [{'text': 'Setup', 'level': 2}],
        'minimum_heading_coverage': 1.0, 'minimum_body_chars': 5}}
    cause = 'Separately marked local permalink controls do not change a section title; real heading words and body requirements remain mandatory.'
    for name, title, body, expected in [
        ('heading-span-copy', '<span id="setup"></span> Copy link to this section Setup', 'Install the package.', True),
        ('heading-local-link', '[Setup](#setup) Copy Anchor Link', 'Install the package.', True),
        ('heading-copy-link', '<span id="setup"></span>Setup [Copy anchor to Setup](#setup)', 'Install the package.', True),
        ('heading-wrong-words', '<span id="setup"></span>Setup Troubleshooting [Copy anchor to Setup](#setup)', 'Install the package.', False),
        ('heading-missing-body', '<span id="setup"></span>Setup [Copy anchor to Setup](#setup)', '', False),
        ('heading-literal-span', '`<span id="setup"></span>` Setup', 'Install the package.', False),
    ]:
        yield row(name, '## ' + title + '\n\n' + body, expected, headings, cause)

    bounded = deepcopy(table)
    bounded['acceptance_contract']['table_scope']['start_pattern'] = r'(?m)^\s*#{0,6}\s*Records\s*$'
    cause = 'A native heading permalink is layout when locating a declared table section; another section cannot satisfy the boundary.'
    for name, heading, expected in [('table-scope-permalink', 'Records', True), ('table-scope-wrong-title', 'Other', False)]:
        title = '## <span id="records"></span>' + heading + ' [Copy anchor to Records](#records)'
        # No HTML table appears here; the declared heading still owns the rows.
        yield row(name, title + '\n\n' + md, expected, bounded, cause)

    reference = ('A guide introduces the sample.\n\n> ```text\n> alpha beta gamma delta epsilon zeta eta theta\n> ```\n\n'
                 'The closing paragraph explains the complete final result in clear words.')
    body_case = {'body_requirements': body_requirements(reference)}
    cause = 'An unrelated HTML span must preserve surrounding Markdown and quoted-code line boundaries during body projection.'
    yield row('body-inline-span', reference + '\n\n<span id="comment"></span>', True, body_case, cause)
    yield row('body-missing-ending', reference.split('The closing paragraph')[0] + '\n<span id="comment"></span>', False, body_case, cause)

    fields = {'name': 'Alpha', 'description': 'A complete example description.'}
    cards = {'acceptance_contract': {'version': 1, 'schema': 'name_description', 'minimum_records': 1,
        'stable_text_anchors': [], 'source_membership': {'kind': 'fixed', 'fields': ['description', 'name'],
        'record_hashes': [source_record_hash(fields, ['description', 'name'], 'name_description')]}}}
    card = '- [![Image](/alpha.png)](/alpha)\n\n  [Alpha](/alpha)\n\n  A complete example description.\n'
    preface = 'Search:\n\nSort by:\nAlphabetical\nNewest\n\n'
    cause = 'Explicit image/title cards do not promote an unowned preceding form into a source record; explicit unexpected cards still fail source membership.'
    yield row('card-toolbar-preface', preface + card, True, cards, cause, 'structured-extraction')
    yield row('card-missing-description', preface + card.replace('A complete example description.', ''), False, cards, cause, 'structured-extraction')
    yield row('card-unexpected-plain-prefix-record', 'Intruder\nAn unexpected record.\n\n' + card, False, cards, cause, 'structured-extraction')
    yield row('card-unexpected-prefix-record', '## Intruder\n\nAn unexpected record.\n\n' + card, False, cards, cause, 'structured-extraction')

    fields = {'method': 'GET', 'path': '/entry', 'summary': 'Read an entry'}
    operations = {'acceptance_contract': {'version': 1, 'schema': 'api_operation', 'minimum_records': 1,
        'stable_text_anchors': [], 'source_membership': {'kind': 'fixed', 'fields': ['method', 'path', 'summary'],
        'record_hashes': [source_record_hash(fields, ['method', 'path', 'summary'], 'api_operation')]}}}
    cause = 'Only a trailing exact operation self-echo after a real summary is a UI control; a different path or absent summary is not equivalent.'
    for name, summary, expected in [
        ('operation-self-echo', 'Read an entry\nauthorization button unlocked get /entry', True),
        ('operation-other-path', 'Read an entry\nauthorization button unlocked get /other', False),
        ('operation-no-summary', 'authorization button unlocked get /entry', False),
    ]:
        yield row(name, 'GET\n/entry\n' + summary, expected, operations, cause, 'structured-extraction')

    links = {'composite_acceptance': {'version': 1, 'groups': [{'id': 'entries', 'kind': 'named_link',
        'minimum_records': 2, 'hosts': ['example.test'], 'entry_path': '/entry/[ab]'}]}}
    intro = '# Guide\n\n<table><tr><td><a href="/entry/a">Next</a></td></tr></table>\n\nRead the documentation before selecting an entry.\n\n'
    cause = 'Projecting incidental HTML must retain independent Markdown list line boundaries and must not admit ordinary prose links as records.'
    yield row('mixed-directory-lines', intro + '[Alpha](/entry/a)\n[Beta](/entry/b)', True, links, cause)
    yield row('mixed-directory-prose', intro + 'Read [Beta](/entry/b) for more information.', False, links, cause)

    escapes = {'acceptance_contract': {'version': 1, 'schema': 'named_link',
        'minimum_records': 1, 'hosts': ['example.test'], 'entry_path': '^/item$',
        'stable_text_anchors': []}}
    cause = 'HTML escape scanning must visit each backslash run once without promoting prose links into records.'
    yield row('escape-run-sibling', '<span></span>\n' + r'payload \\x' + '\n[Valid](/item)', True, escapes, cause, 'answer-surface')
    yield row('escape-run-prose', '<span></span>\nRead ' + r'payload \\x' + ' [Entry](/item)', False, escapes, cause, 'answer-surface')

    # This alias is pinned by an independent HTTP capture, not inferred from
    # any provider answer. Accept only the captured release and stable alias.
    directory = {'composite_acceptance': {'version': 1, 'groups': [
        {'id': 'intro', 'kind': 'named_link', 'minimum_records': 2,
         'hosts': ['docs.djangoproject.com'],
         'entry_path': r'/en/(?:stable|6\.1)/intro/(?:tutorial01|tutorial02)'}]}}
    cause = 'Independent reference HTTP metadata and canonical URL bind stable to Django 6.1; other versions, hosts and incomplete directories remain invalid.'
    for name, host, version, second, expected in [
        ('django-stable-alias', 'docs.djangoproject.com', 'stable', True, True),
        ('django-captured-release', 'docs.djangoproject.com', '6.1', True, True),
        ('django-other-release', 'docs.djangoproject.com', '6.0', True, False),
        ('django-wrong-host', 'unrelated.test', '6.1', True, False),
        ('django-missing-entry', 'docs.djangoproject.com', '6.1', False, False),
    ]:
        text = f'[First tutorial](https://{host}/en/{version}/intro/tutorial01/)'
        if second:
            text += f'\n[Second tutorial](https://{host}/en/{version}/intro/tutorial02/)'
        yield row(name, text, expected, directory, cause, 'reference-evidence')


@pytest.mark.parametrize('control', list(scoring_controls()), ids=lambda row: row['id'])
def test_native_serialization_controls(control):
    metrics = score_attempt(control['case'], control['artifact'].encode(), ok=control['ok'])
    assert task_passed(control['ok'], metrics, 'body') is control['expected_task_pass']
