"""Native list items own their name/description without borrowing siblings."""
import pytest
from lexbench_webfetch.stable_tasks import evaluate_stable_task

CONTRACT = {'version': 1, 'schema': 'name_description', 'minimum_records': 2,
            'stable_text_anchors': []}

@pytest.mark.parametrize('second,passed', [
    ('<a>Beta</a><p>Second description.</p>', True),
    ('<a>Beta</a>', False),
    ('<p>Second description.</p>', False),
    ('<a>Alpha</a><p>First description.</p>', False),
])
def test_native_list_ownership(second, passed):
    html = '<main><ul><li><a>Alpha</a><p>First description.</p></li><li>' + second + '</li></ul></main>'
    assert evaluate_stable_task(html, CONTRACT)['stable_task_pass'] is passed


def test_nested_list_is_not_counted_twice_and_hidden_item_cannot_count():
    html = '<ul><li><ul><li><a>Alpha</a><p>First description.</p></li></ul></li>' \
           '<li style="display:none"><a>Beta</a><p>Second description.</p></li></ul>'
    result = evaluate_stable_task(html, CONTRACT)
    assert result['stable_complete_record_count'] == 1
    assert not result['stable_task_pass']


@pytest.mark.parametrize('wrapper', ['nav', 'header', 'footer', 'aside', 'div role="navigation"'])
@pytest.mark.parametrize('body_records', [0, 1, 2])
def test_auxiliary_list_items_cannot_fill_body_record_quota(wrapper, body_records):
    items = '<li><a>Menu one</a><p>Menu description one.</p></li>' \
            '<li><a>Menu two</a><p>Menu description two.</p></li>'
    auxiliary = f'<{wrapper}><ul>{items}</ul></{wrapper.split()[0]}>'
    body = ''.join(f'<li><a>Product {i}</a><p>Product description {i}.</p></li>'
                   for i in range(body_records))
    content = auxiliary + '<main><ul>' + body + '</ul></main>'
    measured = evaluate_stable_task(content, CONTRACT)
    assert measured['stable_complete_record_count'] == body_records
    assert measured['stable_task_pass'] is (body_records == 2)


@pytest.mark.parametrize('variant', ['complete', 'split', 'hidden', 'duplicate'])
def test_named_cards_keep_their_own_visible_description(variant):
    import json
    from pathlib import Path
    from lexbench_webfetch.metrics import task_passed
    from lexbench_webfetch.scoring import score_attempt

    cases = json.loads(Path('src/harness/benchmarks/scoring-regressions.json').read_bytes())['cases']
    key = 'nested-card-split' if variant == 'split' else 'nested-card-complete'
    control = next(c for c in cases if c['id'] == key)
    html = control['artifact']
    if variant == 'hidden':
        html = html.replace('class="item-subtitle">Pale', 'class="item-subtitle" hidden>Pale')
    if variant == 'duplicate':
        html = html.replace('Birch', 'Cedar').replace('Pale bark', 'Evergreen tree')
    metrics = score_attempt(control['case'], html.encode(), ok=True, metadata=control['metadata'])
    assert task_passed(True, metrics, 'body') is (variant == 'complete')


def test_projected_card_text_is_available_to_native_text_consumers():
    from lexbench_webfetch.dynamic_lists import scoped_html

    root = scoped_html(
        '<div><template shadowrootmode="open">Cedar<p>Evergreen tree</p>'
        '<template>Draft</template><p hidden>Hidden</p><slot>Fallback</slot>'
        '<x-card><template shadowrootmode="closed">Birch</template></x-card>'
        '</template><span>Assigned</span></div>'
    )
    assert root.get_text(separator='|') == 'Cedar|Evergreen tree|Assigned|Birch'
