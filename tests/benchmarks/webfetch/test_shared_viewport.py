"""Evidence from one page must be visible in one consistent viewport."""

import tracemalloc

import pytest

from lexbench_webfetch.dynamic_lists import initial_page_html, visible_html_text


@pytest.mark.parametrize("upper,expected", [("600px", False), ("50em", True), ("1000px", True)])
def test_parent_and_child_share_viewport_height(upper, expected):
    page = f"""<html><head><style>
      @media (min-height:800px) {{ .parent {{ display:block!important }} }}
      @media (max-height:{upper}) {{ .child {{ display:block!important }} }}
    </style></head><body>
      <div class="parent" style="display:none">
        <div class="child" style="display:none">Details</div>
      </div>
    </body></html>"""
    projected = initial_page_html(page, exclude_controls=False)
    assert ("Details" in visible_html_text(projected)) is expected


def test_repeated_cards_do_not_retain_a_tree_per_screen():
    rules = "".join(
        f"@media (min-height:{height}px) {{ .card {{display:block}} }}"
        for height in range(200, 800, 100)
    )
    rules += "".join(
        f"@media (min-width:{width}px) {{ .card {{visibility:visible}} }}"
        for width in range(300, 1200, 100)
    )
    rules += "".join(
        f"@media ({feature}) {{ .card {{visibility:visible}} }}"
        for feature in ("prefers-color-scheme:dark", "prefers-reduced-motion:reduce",
                        "hover:hover", "inverted-colors:inverted", "forced-colors:active")
    )
    rules += "".join(
        f"@media (min-resolution:{density}dppx) {{ .card {{display:block}} }}"
        for density in (1, 1.25, 1.5, 2, 2.5, 3)
    )
    cards = "".join(f'<div class="card" style="--index:{i}">Details</div>' for i in range(1000))
    page = f"<html><head><style>{rules}</style></head><body>{cards}</body></html>"
    tracemalloc.start()
    try:
        projected = initial_page_html(page, exclude_controls=False)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert visible_html_text(projected).count("Details") == 1000
    assert '--index:999;' in projected
    assert peak < 32 * 1024 * 1024


@pytest.mark.parametrize("ceiling,expected", [("", True), ("200px", True), ("100px", False)])
def test_landscape_inside_one_breakpoint_interval(ceiling, expected):
    upper = f" and (max-width:{ceiling})" if ceiling else ""
    page = f"""<html><head><style>
        .card {{ display:none }}
        @media (orientation:landscape){upper} {{ .card {{ display:block }} }}
        @media (max-width:100px), (max-height:100px) {{ .card {{ display:none }} }}
    </style></head><body><div class="card">Details</div></body></html>"""
    projected = initial_page_html(page, exclude_controls=False)
    assert ("Details" in visible_html_text(projected)) is expected


def test_unstyled_siblings_do_not_consume_the_viewport_budget():
    features = ("prefers-color-scheme:dark", "prefers-reduced-motion:reduce", "hover:hover",
                "inverted-colors:inverted", "forced-colors:active", "prefers-reduced-transparency:reduce",
                "min-resolution:2dppx", "min-resolution:3dppx", "min-resolution:4dppx")
    rules = "".join(f"@media ({feature}) {{ .menu {{display:block}} }}" for feature in features)
    page = f"""<html><head><style>.menu {{display:none}}{rules}</style></head>
        <body>{'<br>' * 4500}<div class="menu">Video</div></body></html>"""
    projected = initial_page_html(page, exclude_controls=False)
    assert "Video" in visible_html_text(projected)


@pytest.mark.parametrize("neighbors", ['<br style="color:red">' * 4500, '<aside>News</aside>'], ids=['color', 'media'])
def test_unrelated_styles_cannot_hide_a_menu(neighbors):
    features = ("prefers-color-scheme:dark", "prefers-reduced-motion:reduce", "hover:hover",
                "inverted-colors:inverted", "forced-colors:active", "prefers-reduced-transparency:reduce",
                "min-resolution:2dppx", "min-resolution:3dppx", "min-resolution:4dppx")
    rules = "".join(f"@media ({feature}) {{ .menu {{display:block}} }}" for feature in features)
    unrelated = "".join(f"@media (min-width:{px}px) {{ aside {{display:block}} }}" for px in range(100, 110))
    page = f"""<html><head><style>.menu {{display:none}}{rules}{unrelated}</style></head>
        <body style="display:block">{neighbors}<div class="menu">Video</div></body></html>"""
    projected = initial_page_html(page, exclude_controls=False)
    assert "Video" in visible_html_text(projected)


def test_constant_ancestors_do_not_exhaust_the_responsive_menu_budget():
    features = ("prefers-color-scheme:dark", "prefers-reduced-motion:reduce", "hover:hover",
                "inverted-colors:inverted", "forced-colors:active", "prefers-reduced-transparency:reduce",
                *(f"min-resolution:{i}dppx" for i in range(1, 7)))
    query = ", ".join(f"({feature})" for feature in features)
    menu = '<div class="menu">Video</div>'
    nested = '<div style="display:block">' * 600 + menu + '</div>' * 600
    page = f"""<html><head><style>.menu {{display:none}}
        @media {query} {{ .menu {{display:block}} }}</style></head><body>{nested}</body></html>"""
    assert "Video" in visible_html_text(initial_page_html(page, exclude_controls=False))
