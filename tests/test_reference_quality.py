import subprocess
import sys
import unittest
from lexbench_webfetch.reference_quality import audit_reference, clean_reference_text, blocked_page_hits, markdown_link_destinations, markdown_links, reference_anchor_in_text, script_payload_shell, visible_markdown_links
from lexbench_webfetch.metrics import normalize_for_match
from harness.web_fetch.models import execution_id


class ReferenceQualityTests(unittest.TestCase):
    def test_literal_span_results_do_not_share_mutable_state(self):
        from lexbench_webfetch.reference_quality import markdown_literal_spans
        text = 'Source prose\n```html\n<div>Example</div>\n```\nMore prose'
        expected = markdown_literal_spans(text)
        self.assertTrue(expected)
        changed = markdown_literal_spans(text)
        changed.clear()
        self.assertEqual(markdown_literal_spans(text), expected)
        self.assertNotEqual(markdown_literal_spans('Unrelated prose'), expected)

    def test_code_rich_page_with_many_facts_scores_within_budget(self):
        code = """
from lexbench_webfetch.scoring import score_attempt
from lexbench_webfetch.metrics import task_passed
case = {'url':'https://example.test/', 'min_content_chars':1,
        'required_facts':[{'id':str(i),'alternatives':['Required fact '+str(i)+'.']} for i in range(70)]}
text = '\\n'.join('Section '+str(i)+'\\n```html\\n<div title="<!-- quoted -->">Example '+str(i)+'</div>\\n```\\nRequired fact '+str(i)+'.\\n' for i in range(70))
for present in (True,False):
    actual = text if present else text.replace('Required fact 69.','Missing final fact.')
    metrics = score_attempt(case,actual.encode(),ok=True)
    assert task_passed(True,metrics) is present
"""
        result = subprocess.run([sys.executable, '-c', code], capture_output=True,
                                text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_unmatched_markdown_brackets_preserve_body_scoring_within_budget(self):
        code = """
from lexbench_webfetch.scoring import score_attempt
case = {'id': 'body', 'url': 'https://example.test/', 'track': 'web',
        'acceptance_contract': {'version': 1, 'schema': 'body_text',
            'minimum_records': 0, 'stable_text_anchors': [
                {'id': 'body', 'alternatives': ['Source prose']}]}}
for brackets in ('[' * 20000, '[x](' * 5000):
    for present in (True, False):
        text = ('Source prose' if present else 'Unrelated prose') + brackets
        result = score_attempt(case, text.encode(), ok=True)
        assert result['content_pass'] is present
"""
        result = subprocess.run([sys.executable, '-c', code], capture_output=True,
                                text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_nested_and_escaped_link_delimiters_retain_existing_destinations(self):
        samples = [
            (r'[Docs \[with note](/guide)', r'Docs \[with note', '/guide'),
            ('[Docs [nested]](/guide(a))', 'Docs [nested]', '/guide(a)'),
            (r'[Docs](/guide\))', 'Docs', '/guide)'),
        ]
        for text, label, destination in samples:
            with self.subTest(text=text):
                self.assertEqual([(link.label, link.destination)
                                  for link in markdown_links(text)],
                                 [(label, destination)])
        self.assertEqual(markdown_links(r'\[Docs](/guide)'), [])
        self.assertIn('/guide', visible_markdown_links(r'\[Docs](/guide)'))

    def test_script_payload_shell_rejects_state_dump_but_not_readable_js_article(self):
        state = '\n'.join(
            f'window.__STATE{i}__ = {{"article":"Required readable sentence {i}",'
            + '"payload":"' + ('x' * 900) + '"};'
            for i in range(12)
        )
        # One dominant minified line is the actual failure shape.
        state = 'Page title\n' + state.replace('\n', '') + '\n' + '\n'.join(
            f'//# sourceURL=/bundle-{i}.js' for i in range(12))
        self.assertTrue(script_payload_shell(state))

        article = ('# Reading JavaScript application state\n' +
                   ('This article explains why readable prose remains the task output.\n' * 120) +
                   '```js\nwindow.__STATE__ = {article: "example"};\n```\n')
        self.assertFalse(script_payload_shell(article))
    def test_blocked_page_heading_accepts_markdown_emphasis_without_prose_false_positive(self):
        self.assertEqual(blocked_page_hits('**Error: Forbidden / 403**'),
                         ['**Error: Forbidden / 403**'])
        self.assertEqual(blocked_page_hits(
            'This article explains an Error: Forbidden / 403 response.'), [])
        variants = [
            '# Testing to determine if you are a bot!',
            '# Checking if you are not a bot',
            '# Checking you are not a bot',
            '# Verifying visitor request...',
            '# Pardon Our Interruption',
            '[![openSUSE](favicon.svg) Request on hold](/)',
            '# This is a measure to protect this website from bots',
        ]
        for value in variants:
            with self.subTest(value=value):
                self.assertTrue(blocked_page_hits(value))
        self.assertEqual(blocked_page_hits(
            'The incident report says the request was put on hold.'), [])
    def test_inline_breadcrumb_spacing_is_formatting_not_missing_prose(self):
        variants = ['Settings > AI > Usage', 'Settings>AI>Usage', 'Settings\n>\nAI\n>\nUsage',
                    '[Settings](https://example.com/settings)>AI > Usage']
        self.assertEqual(len({normalize_for_match(value) for value in variants}), 1)
        self.assertEqual(normalize_for_match('管理后台 > AI 使用管理 > AI 使用数据'),
                         normalize_for_match('[管理后台](https://example.com)>AI 使用管理>AI 使用数据'))
    def test_visible_text_normalization_handles_emphasis(self):
        self.assertEqual(
            normalize_for_match('the official resource for the *[Team Fortress](/wiki/tf)* series.'),
            normalize_for_match('the official resource for the Team Fortress series.'),
        )
    def test_balanced_multiline_nested_markdown_separates_image_metadata(self):
        value=('Badge [\n![\ncode style: prettier\n]\n(\nhttps://img.example/badge.svg\n)\n]\n'
               '(\nhttps://example.com/project\n) Contributing')
        visible=visible_markdown_links(value)
        self.assertNotIn('code style: prettier',visible)
        self.assertIn('code style: prettier',visible_markdown_links(value, include_image_alt=True))
        self.assertIn('Contributing',visible)
        self.assertNotIn('img.example',visible)
        self.assertNotIn('example.com/project',visible)
        titled=markdown_links('[Docs](https://example.com/a?x=1 "Reference title")')
        self.assertEqual(titled[0].destination,'https://example.com/a?x=1')
        self.assertEqual(markdown_links('['+'x'*9000),[])
        self.assertEqual(markdown_link_destinations(
            '[![Moon](//cdn.example/moon(large).jpg)](/file/moon)'),
            ['/file/moon', '//cdn.example/moon(large).jpg'])

    def test_escaped_literal_bang_before_link_is_not_an_image(self):
        odd = r'OpenWrt wants you\![Join the project](#join)'
        even = r'OpenWrt wants you\\![Join the project](avatar.png)'

        odd_links = markdown_links(odd)
        self.assertEqual([(link.label, link.is_image) for link in odd_links],
                         [('Join the project', False)])
        self.assertEqual(normalize_for_match(visible_markdown_links(odd)),
                         normalize_for_match('OpenWrt wants you! Join the project'))

        even_links = markdown_links(even)
        self.assertEqual([(link.label, link.is_image) for link in even_links],
                         [('Join the project', True)])
    def test_relative_path_autolinks_are_visible_but_html_closing_tags_are_not_rewritten(self):
        value = ('Questions: </help/start>, </help/advanced>, or '
                 '[Support](https://support.example.test/). </div>')
        visible = visible_markdown_links(value)
        self.assertEqual(visible,
                         'Questions: /help/start, /help/advanced, or Support. </div>')
        self.assertEqual(normalize_for_match(value),
                         normalize_for_match(
                             'Questions: /help/start, /help/advanced, or Support. </div>'))
    def test_breadcrumb_normalization_preserves_semantic_differences(self):
        for left, right in [('Settings > AI', 'Settings AI'), ('x > 10', 'x < 10'),
                            ('x > 10', 'x >= 10'), ('x > 10', 'x > 100'),
                            ('x > -10', 'x > 10'), ('a b', 'ab')]:
            self.assertNotEqual(normalize_for_match(left), normalize_for_match(right))
        self.assertNotEqual(normalize_for_match('first\n> second'), normalize_for_match('first second'))
    def test_cleaning_is_narrow_and_idempotent(self):
        raw='不通过 -10.5% C++ a\u200db\n正文\u200b\ufeff'
        clean=clean_reference_text(raw)
        self.assertEqual(clean,'不通过 -10.5% C++ a\u200db\n正文')
        self.assertEqual(clean_reference_text(clean),clean)
    def test_quality_gates(self):
        facts=[{'id':'a','alternatives':['absent']},{'id':'b','alternatives':['absent']}]
        issues=audit_reference('bad\ufffd\x00',facts,normalize=normalize_for_match)
        for expected in ['replacement_character','unexpected_control_character','fact_absent_from_reference:a','duplicate_fact:b']:
            self.assertIn(expected,issues)
        structured=[{'id':'entry-1-method','alternatives':['GET']},
                    {'id':'entry-2-method','alternatives':['GET']}]
        self.assertNotIn('duplicate_fact:entry-2-method',
                         audit_reference('GET',structured,normalize=normalize_for_match))
    def test_short_valid_reference_is_not_rejected(self):
        self.assertEqual(audit_reference('Dummy PDF file',[{'id':'title','alternatives':['Dummy PDF file']}],normalize=normalize_for_match),[])
    def test_reference_anchor_preserves_punctuation_but_accepts_capture_layout(self):
        reference = 'Python\nis a\nhigh-level\n,\ngeneral-purpose programming language'
        self.assertTrue(reference_anchor_in_text(
            reference, 'Python is a high-level, general-purpose programming language'))
        self.assertFalse(reference_anchor_in_text(
            reference, 'Python is a high-level general-purpose programming language'))
        facts = [{'id':'lead','alternatives':[
            'Python is a high-level general-purpose programming language']}]
        self.assertIn('fact_absent_from_reference:lead',
                      audit_reference(reference,facts,normalize=normalize_for_match))
    def test_run_identifier_is_stable_and_distinguishes_retests(self):
        r={'attempt_id':'provider__case__r001','started_at':'2026-09-02T01:00:00Z'}
        self.assertEqual(execution_id(r),execution_id(dict(r)))
        self.assertNotEqual(execution_id(r),execution_id({**r,'started_at':'2026-09-02T02:00:00Z'}))


def test_template_comments_before_inline_and_block_elements():
    from lexbench_webfetch.reference_quality import is_html_document_or_fragment

    prefix = '<!doctype html>\n' + '<!-- slot --><!---->' * 80
    assert not is_html_document_or_fragment(prefix + '<a href="/">Home</a>')
    assert is_html_document_or_fragment(prefix + '<!doctype html>\n<section>News</section>')
    assert not is_html_document_or_fragment('<!-- unfinished <div>')


def test_frame_limits_and_list_boundaries_in_plain_responses():
    from copy import deepcopy
    from lexbench_webfetch.scoring_regressions import load_scoring_regressions
    from lexbench_webfetch.scoring import score_attempt
    from lexbench_webfetch.metrics import task_passed

    controls = load_scoring_regressions()

    def passes(name, change, minimum=None):
        row = deepcopy(controls['literal-cards-' + name])
        if minimum:
            row['case']['source_benchmark']['comment_contract']['minimum_comments'] = minimum
        result = score_attempt(row['case'], change(row['artifact']).encode(), ok=True, metadata=row['metadata'])
        return task_passed(True, result, 'body')

    assert not passes('frame-visible', lambda text: text.replace('<iframe', '<iframe width="0" height="0"'))
    assert not passes('frame-visible', lambda text: text * 101)
    assert not passes('sort-complete', lambda text: text.replace('Newest', 'Newest\nExtra device\nUnexpected details'))
    assert passes('time-complete', lambda _: (
        'Benchmark page\nComments\nAlice:\nFirst reply\nJanuary 1, 2026 at 10:00\n'
        'Bob:\nSecond reply\nJanuary 2, 2026 at 10:00\nCarol:\nThird reply'), 3)
    assert passes('time-complete', lambda _: (
        'Benchmark page\nComments\nAlice: First reply\nContinuation\nJanuary 1, 2026 at 10:00\n\n'
        'Bob: Second reply\nContinuation\nJanuary 2, 2026 at 10:00\n\nCarol: Third reply'), 3)


def test_inline_frame_named_links_resolve_against_the_child_document():
    from lexbench_webfetch.scoring import score_attempt
    from lexbench_webfetch.metrics import task_passed

    case = dict(url='https://shop.example/catalog', task_kind='body', min_content_chars=1,
                acceptance_contract=dict(version=1, schema='named_link', minimum_records=1,
                                         hosts=['shop.example'], entry_path='/item/1', stable_text_anchors=[]))
    for host in ('shop.example', 'other.example'):
        text = (f'<html><body><iframe data-frame-url="https://{host}/page" '
                'srcdoc="&lt;a href=\'/item/1\'&gt;Widget&lt;/a&gt;"></iframe></body></html>')
        result = score_attempt(case, text.encode(), ok=True, metadata={'answer_format': 'html'})
        assert task_passed(True, result, 'body') == (host == 'shop.example')


def test_plain_comment_controls_separate_authors_and_never_supply_bodies():
    from lexbench_webfetch.scoring_regressions import load_scoring_regressions
    from lexbench_webfetch.scoring import score_attempt

    case = load_scoring_regressions()['literal-cards-time-complete']['case']
    for thread in (
        'Alice\nFirst reply\nJanuary 1, 2026 at 10:00\nReply\nBob\nSecond reply\nJanuary 2, 2026 at 10:00',
        'Alice\nFirst reply\n2026-01-02\n00\nBob\nSecond reply\n2026-01-03\n01',
        'Alice\n2026-01-02 10:00:00\nFirst reply\nBob\n2026-01-03 10:00:00\nSecond reply',
        "Alice\n•\nJan 2 '26\nFirst reply\nBob\n•\nJan 3 '26\nSecond reply",
    ):
        for body, expected in [('Second reply', 2), ('Reply', 1)]:
            text = 'Benchmark page\nComments\n' + thread.replace('Second reply', body)
            result = score_attempt(case, text.encode(), ok=True, metadata={'answer_format': 'plain_text'})
            assert result['article_comment_count'] == expected


def test_dated_logs_inside_one_named_comment_are_not_extra_authors():
    from lexbench_webfetch.scoring_regressions import load_scoring_regressions
    from lexbench_webfetch.scoring import score_attempt

    case = load_scoring_regressions()['literal-cards-time-complete']['case']
    text = ('Benchmark page\nComments\nAlice:\nDeployment log\n2026-01-02 10:00:00\n'
            'Started job\nRetry log\n2026-01-03 10:00:00\nFinished job')
    result = score_attempt(case, text.encode(), ok=True, metadata={'answer_format': 'plain_text'})
    assert result['article_comment_count'] == 1


def test_dated_headers_and_footers_respect_author_positions():
    from lexbench_webfetch.scoring_regressions import load_scoring_regressions
    from lexbench_webfetch.scoring import score_attempt

    case = load_scoring_regressions()['literal-cards-time-complete']['case']

    def count(thread):
        text = 'Benchmark page\nComments\n' + thread
        return score_attempt(case, text.encode(), ok=True, metadata={'answer_format': 'plain_text'})['article_comment_count']

    assert count('Alice\nNote: this worked\nJanuary 1, 2026 at 10:00\nBob\nSecond reply\nJanuary 2, 2026 at 10:00') == 2
    assert count('Alice\n2026-01-01 10:00:00\nFirst reply\nBob:\nDeployment log\n2026-01-02 10:00:00\n'
                 'Started job\nRetry log\n2026-01-03 10:00:00\nFinished job') <= 2
    assert count('Alice\nFirst reply\nJanuary 1, 2026 at 10:00\n12345\nSecond reply\nJanuary 2, 2026 at 10:00') == 2
    assert count('Alice:\nDeployment log\nJanuary 1, 2026 at 10:00\nFirst phase\nStarted job\n'
                 'January 2, 2026 at 10:00\nSecond phase\nFinished job\nJanuary 3, 2026 at 10:00') == 1
    assert count('Alice\n2026-01-02 10:00:00\nNote:\nFirst reply\nBob\n2026-01-03 10:00:00\nSecond reply') == 2
    assert count('Alice: Deployment log\nPhase one\n2026-01-02 10:00:00\nStarted job\n'
                 'Phase two\n2026-01-03 10:00:00\nFinished job') == 1
    assert count('Alice\n2026-01-02 10:00:00\nFirst reply\nNote: details\nBob\n2026-01-03 10:00:00\nSecond reply') == 2


def test_publication_timestamps_before_comment_heading_do_not_count():
    from lexbench_webfetch.article_comments import verify_article_comments
    from lexbench_webfetch.scoring_regressions import load_scoring_regressions

    case = load_scoring_regressions()['literal-cards-time-complete']['case']
    contract = dict(case['source_benchmark']['comment_contract'], text_scope={'body_end': 'Article ending.', 'end_markers': []})
    text = ('Article ending.\nPublished\n2026-01-02 10:00:00\nPublication details\nUpdated\n'
            '2026-01-03 10:00:00\nRevision details\nComments\nAlice:\nOnly reply')
    result = verify_article_comments(text, contract, representation='plain_text')
    assert result['article_comment_count'] == 1


def test_dated_body_paragraph_and_mixed_authorship():
    from lexbench_webfetch.article_comments import verify_article_comments
    from lexbench_webfetch.scoring_regressions import load_scoring_regressions
    contract = load_scoring_regressions()['literal-cards-time-complete']['case']['source_benchmark']['comment_contract']
    prefix = 'Comments\nAlice\n2026-01-01 10:00:00\nFirst reply\n'
    for suffix, maximum in [
        ('Details:\nMore details\nBob\n2026-01-02 10:00:00\nAnother reply', 2),
        ('\nBob: Deployment log\nPhase one\n2026-01-02 10:00:00\nStarted job\nPhase two\n2026-01-03 10:00:00\nFinished job', 2),
    ]:
        result = verify_article_comments(prefix + suffix, contract, representation='plain_text')
        assert result['article_comment_count'] <= maximum
        if suffix.startswith('Details'):
            assert result['article_comments_pass']


def test_paragraph_label_inside_dated_reply_keeps_the_next_author():
    from lexbench_webfetch.scoring_regressions import load_scoring_regressions
    from lexbench_webfetch.scoring import score_attempt

    case = load_scoring_regressions()['literal-cards-time-complete']['case']
    text = ('Benchmark page\nComments\nAlice\n2026-01-02 10:00:00\nFirst reply\n\n'
            'Note: additional details\nBob\n2026-01-03 10:00:00\nSecond reply')
    result = score_attempt(case, text.encode(), ok=True, metadata={'answer_format': 'plain_text'})
    assert result['article_comment_count'] == 2


def test_comment_examples_and_paragraph_labels_do_not_change_author_count():
    from lexbench_webfetch.scoring_regressions import load_scoring_regressions
    from lexbench_webfetch.scoring import score_attempt

    case = load_scoring_regressions()['literal-cards-time-complete']['case']
    for fmt, thread, count in [
        ('markdown', '    1. Pingback: [A](https://example.org/a)\n    2. Pingback: [B](https://example.org/b)', 0),
        ('plain_text', 'Alice\n2026-01-01 10:00:00\nFirst\n\nNote: extra details\nBob\n2026-01-02 10:00:00\n'
         'Second\nCarol\n2026-01-03 10:00:00\nThird', 3),
    ]:
        text = 'Benchmark page\nComments\n\n' + thread
        result = score_attempt(case, text.encode(), ok=True, metadata={'answer_format': fmt})
        assert result['article_comment_count'] == count


def test_embedded_log_stage_names_are_not_comment_authors():
    from lexbench_webfetch.scoring_regressions import load_scoring_regressions
    from lexbench_webfetch.scoring import score_attempt

    case = load_scoring_regressions()['literal-cards-time-complete']['case']
    text = ('Benchmark page\nComments\nAlice\n2026-01-01 10:00:00\nFirst reply\n\nBob: Here is what happened\n'
            'Download\n2026-01-02 10:00:00\nDownloaded files\nInstall\n2026-01-03 10:00:00\nInstalled files')
    result = score_attempt(case, text.encode(), ok=True, metadata={'answer_format': 'plain_text'})
    assert result['article_comment_count'] <= 2


def test_explicit_paragraph_after_dated_thread_keeps_each_reply():
    from lexbench_webfetch.scoring_regressions import load_scoring_regressions
    from lexbench_webfetch.scoring import score_attempt

    case = load_scoring_regressions()['literal-cards-time-complete']['case']
    text = ('Benchmark page\nComments\nAlice\n2026-01-01 10:00:00\nFirst reply\n'
            'Bob\n2026-01-02 10:00:00\nSecond reply\n\nCarol: Third reply')
    result = score_attempt(case, text.encode(), ok=True, metadata={'answer_format': 'plain_text'})
    assert result['article_comment_count'] == 3


def test_explicit_paragraph_after_footer_dates_is_a_separate_reply():
    from lexbench_webfetch.scoring_regressions import load_scoring_regressions
    from lexbench_webfetch.scoring import score_attempt

    case = load_scoring_regressions()['literal-cards-time-complete']['case']
    text = ('Benchmark page\nComments\nAlice\nFirst reply\nJanuary 1, 2026 at 10:00\n'
            'Bob\nSecond reply\nJanuary 2, 2026 at 10:00\n\nCarol: Third reply')
    result = score_attempt(case, text.encode(), ok=True, metadata={'answer_format': 'plain_text'})
    assert result['article_comment_count'] == 3


def test_explicit_tail_requires_a_body_and_respects_standalone_authors():
    from lexbench_webfetch.scoring_regressions import load_scoring_regressions
    from lexbench_webfetch.scoring import score_attempt

    case = load_scoring_regressions()['literal-cards-time-complete']['case']
    prefix = 'Benchmark page\nComments\nAlice\n2026-01-01 10:00:00\nFirst reply\nBob:\n'
    for body, count in [('2026-01-02 10:00:00', 1), ('Second reply\n\nContext: more detail', 2)]:
        result = score_attempt(case, (prefix + body).encode(), ok=True, metadata={'answer_format': 'plain_text'})
        assert result['article_comment_count'] == count


def test_colon_in_a_footer_dated_body_does_not_end_the_thread():
    from lexbench_webfetch.scoring_regressions import load_scoring_regressions
    from lexbench_webfetch.scoring import score_attempt

    case = load_scoring_regressions()['literal-cards-time-complete']['case']
    text = ('Benchmark page\nComments\nAlex\nFirst reply\nJanuary 1, 2026 at 10:00\n'
            'Robin\nSecond reply\n\nReason: more detail\nJanuary 2, 2026 at 10:00\n'
            'Pat\nThird reply\nJanuary 3, 2026 at 10:00')
    result = score_attempt(case, text.encode(), ok=True, metadata={'answer_format': 'plain_text'})
    assert result['article_comment_count'] == 3
