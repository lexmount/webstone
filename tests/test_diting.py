"""Diting follows the same single-answer CLI boundary as other local entrants."""

import pytest

from harness.web_fetch.providers import build_provider
from lexbench_webfetch.models import EvalCase


def test_diting_uses_native_cli_for_every_text_category():
    provider = build_provider("diting", {"type": "markdown_cli", "engine": "diting"})
    for group in ("web", "dynamic", "articles", "document", "challenge", "risk_control", "video"):
        case = EvalCase("id", "name", "https://example.org", "category", [], track=group)
        argv = provider.command(case)
        assert argv[:3] == ["diting", "markdown", case.url]
        assert argv[argv.index("--timeout") + 1] == "45000"
        assert "mcp" not in argv


def test_diting_cannot_fall_back_to_mcp():
    with pytest.raises(ValueError):
        build_provider("old", {"type": "diting"})
    provider = build_provider("diting", {"type": "markdown_cli", "engine": "diting"})
    case = EvalCase("id", "name", "https://example.org", "category", [], task_kind="file")
    assert provider.fetch(case, 45).error_type == "unsupported_file"
