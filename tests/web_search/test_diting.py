"""Diting Web Search: self-hosted POST /search with optional DITING_TOKEN bearer auth."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.web_search.adapters import adapter_for
from harness.web_search.core import (
    execution_resources,
    normalize,
    normalize_response,
    request_body,
)
from harness.web_search.report import build, check, load_run
from harness.web_search.runner import provider_request, run

ENDPOINT = "http://127.0.0.1:8089/search"


def diting_profile(*, key_env=None, output_options=None):
    method = {
        "id": "diting",
        "label": "Diting Search",
        "adapter": "diting",
        "endpoint": ENDPOINT,
        "currency": "USD",
        "price_per_1000": 0,
        "billing": "http-200",
    }
    if key_env is not None:
        method["key_env"] = key_env
    if output_options is not None:
        method["output_options"] = output_options
    return {
        "schema": "web-search/1",
        "title": "Synthetic Diting Search scenarios",
        "protocol": {
            "top_k": 5,
            "normalize_top_k": True,
            "result_url_resolution": "request-url/2",
            "rounds": 1,
            "score_round": 0,
            "concurrency": 1,
            "server_timeout_ms": 1000,
            "client_timeout_s": 2,
            "interval_s": 0,
            "retry": False,
            "order": "complete provider batches",
            "max_calls_per_method": 2,
        },
        "methods": [method],
        "cases": [
            {
                "id": f"fixture-{i}",
                "query": f"Synthetic query {i}",
                "family": "web",
                "language": "en",
                "origin": "Synthetic fixture",
                "anchors": [f"https://reference.invalid/{i}"],
            }
            for i in range(2)
        ],
    }


def native(count=5, *, with_content=False):
    return {
        "query": "Synthetic query 0",
        "number_of_results": count,
        "results": [
            {
                "title": f"Result {i}",
                "url": f"https://example.org/{i}",
                "snippet": "text",
                "engines": ["bing", "duckduckgo"],
                "score": 2.0 - i * 0.1,
                "content": f"# Result {i}\nBody text" if with_content else None,
                "content_truncated": False,
                "fetch_error": None,
            }
            for i in range(count)
        ],
    }


class DitingSearchContracts(unittest.TestCase):
    def test_request_uses_native_q_and_max_results(self):
        query = 'site:docs.python.org "asyncio" 中文'
        self.assertEqual(
            request_body("diting", {"query": query}, {"top_k": 5}),
            {"q": query, "max_results": 5},
        )
        adapter = adapter_for("diting")
        self.assertFalse(adapter.provider_default_limit)
        self.assertEqual(adapter.http_method, "POST")
        self.assertFalse(adapter.requires_key)
        self.assertEqual(
            provider_request(
                {"adapter": "diting", "endpoint": ENDPOINT},
                {"q": "x", "max_results": 5},
            ),
            (ENDPOINT, {"q": "x", "max_results": 5}),
        )

    def test_source_domains_use_the_same_site_operators_as_other_serp_arms(self):
        case = {
            "query": "a source query",
            "source": "github",
            "domains": ["github.com", "gist.github.com"],
        }
        body = request_body("diting", case, {"top_k": 5})
        self.assertEqual(body["q"], "a source query (site:github.com OR site:gist.github.com)")
        self.assertEqual(body["max_results"], 5)

    def test_language_and_optional_native_parameters_are_validated(self):
        policy = {"top_k": 5, "locale_policy": "query-language/1"}
        english = {"query": "q", "language": "en"}
        chinese = {"query": "问题", "language": "zh"}
        options = {
            "language": "en-US",
            "categories": "general",
            "engines": ["bing", "duckduckgo"],
            "fetch_top": True,
            "use_proxy": False,
        }
        self.assertEqual(
            request_body("diting", english, policy, options),
            {
                "q": "q",
                "max_results": 5,
                "language": "en-US",
                "categories": "general",
                "engines": ["bing", "duckduckgo"],
                "fetch_top": 5,
                "use_proxy": False,
            },
        )
        self.assertEqual(
            request_body("diting", chinese, policy, {"language": "en-US", "fetch_top": False}),
            {"q": "问题", "max_results": 5, "fetch_top": 0},
        )
        for bad in (
            {"unsupported": "x"},
            {"language": ""},
            {"categories": ""},
            {"engines": []},
            {"engines": ["bing", ""]},
            {"engines": "bing"},
            {"fetch_top": 5},
            {"use_proxy": 1},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                request_body("diting", english, policy, bad)

    def test_output_fields_declare_page_body_only_when_fetch_top_is_enabled(self):
        adapter = adapter_for("diting")
        self.assertIsNone(adapter.field_map({"adapter": "diting"})["page_body"])
        self.assertIsNone(
            adapter.field_map({"adapter": "diting", "output_options": {"fetch_top": False}})[
                "page_body"
            ]
        )
        self.assertEqual(
            adapter.field_map({"adapter": "diting", "output_options": {"fetch_top": True}})[
                "page_body"
            ],
            "content",
        )
        with self.assertRaises(ValueError):
            adapter.field_map({"adapter": "diting", "output_options": {"fetch_top": "yes"}})

    def test_normalizes_results_content_and_slot_cutoff(self):
        rows = normalize(native(8), "diting", 5, project_slots=True)
        self.assertEqual([r["url"] for r in rows], [f"https://example.org/{i}" for i in range(5)])
        self.assertTrue(all(r["snippet"] == "text" for r in rows))
        self.assertTrue(all(not r["content"] and not r["summary"] for r in rows))
        body_rows = normalize(native(3, with_content=True), "diting", 5, project_slots=True)
        self.assertEqual(body_rows[0]["content"], "# Result 0\nBody text")
        protocol = {"top_k": 5, "normalize_top_k": True, "result_url_resolution": "request-url/2"}
        tail = native(5)
        tail["results"].append(None)
        self.assertEqual(len(normalize_response(tail, {"adapter": "diting"}, protocol)), 5)

    def test_errors_and_malformed_envelopes_are_not_scored_as_empty(self):
        self.assertEqual(
            normalize({"query": "x", "number_of_results": 0, "results": []}, "diting", 5), []
        )
        failure = adapter_for("diting").failure
        self.assertTrue(failure({"error": "unknown engine \"bad\"", "error_kind": "bad_request"}))
        self.assertFalse(failure(native(1)))
        for invalid in (
            {},
            {"results": None},
            {"results": [None]},
            {"error": "unauthorized", "error_kind": "unauthorized"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                normalize(invalid, "diting", 5)

    def test_no_missing_snippet_is_invented(self):
        row = normalize(
            {"results": [{"url": "https://example.org/", "title": "Only a title"}]}, "diting", 5
        )[0]
        self.assertEqual(row["snippet"], "")
        self.assertEqual(row["content"], "")
        self.assertIsNone(row["date"])

    def test_unauthenticated_and_token_gated_matrices_run_and_build_report(self):
        for mode, key_env, env, expected_header in (
            ("local-open", None, {}, None),
            ("bearer-token", "DITING_TOKEN", {"DITING_TOKEN": "diting-test-token-0123"},
             "Authorization: Bearer diting-test-token-0123"),
        ):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                profile = diting_profile(key_env=key_env, output_options={"language": "en-US"})
                path = root / "input.json"
                path.write_text(json.dumps(profile), encoding="utf-8")
                calls = []

                def http(
                    url,
                    body=None,
                    header=None,
                    timeout=20,
                    *,
                    _expected_header=expected_header,
                    _calls=calls,
                ):
                    receipt = dict(
                        http_status=200,
                        elapsed_ms=1,
                        transport_exit=0,
                        transport_error="",
                    )
                    if not url.startswith(ENDPOINT):
                        return receipt, b"reference " * 20
                    self.assertEqual(header, _expected_header)
                    _calls.append(body)
                    return receipt, json.dumps(native(5)).encode()

                with (
                    patch("harness.web_search.runner.http_call", side_effect=http),
                    patch("harness.web_search.runner.load_runtime_env"),
                    patch.dict(os.environ, env, clear=False),
                ):
                    run(path, root / "run", certified=True)
                _, rows, receipt = load_run(root / "run")
                self.assertEqual(
                    calls,
                    [
                        {"q": c["query"], "max_results": 5, "language": "en-US"}
                        for c in profile["cases"]
                    ],
                )
                self.assertEqual(receipt["physical_call_count"], 2)
                self.assertTrue(all(len(r["results"]) == 5 for r in rows))
                report_dir = root / "report"
                build(report_dir, source=root / "run")
                check(report_dir)
                self.assertTrue((report_dir / "index.html").is_file())

    def test_required_key_adapters_still_reject_missing_key_env(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            profile = diting_profile()
            profile["methods"][0]["adapter"] = "everyinfra"
            profile["methods"][0]["endpoint"] = "https://api.everyinfra.com/api/v1/search"
            path = root / "input.json"
            path.write_text(json.dumps(profile), encoding="utf-8")
            with (
                patch("harness.web_search.runner.load_runtime_env"),
                self.assertRaisesRegex(ValueError, "requires key_env"),
            ):
                run(path, root / "run", certified=True)

    def test_execution_resources_handles_unauthenticated_methods(self):
        profile = diting_profile()
        profile["methods"].append(dict(profile["methods"][0], id="diting-body"))
        profile["execution_policy"] = {
            "resources": {"diting": {"capacity": 1}, "diting-body": {"capacity": 1}},
        }
        self.assertEqual(
            execution_resources(profile),
            {"diting": ("diting",), "diting-body": ("diting-body",)},
        )


if __name__ == "__main__":
    unittest.main()
