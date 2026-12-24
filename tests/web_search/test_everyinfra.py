"""EveryInfra Web Search: POST /api/v1/search with tool='web'."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.web_search.adapters import adapter_for
from harness.web_search.core import normalize, normalize_response, request_body
from harness.web_search.report import build, check, load_run
from harness.web_search.runner import provider_request, run

ENDPOINT = "https://api.everyinfra.com/api/v1/search"


def everyinfra_profile():
    return {
        "schema": "web-search/1",
        "title": "Synthetic EveryInfra Search scenarios",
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
        "methods": [
            {
                "id": "everyinfra",
                "label": "EveryInfra Web Search",
                "adapter": "everyinfra",
                "endpoint": ENDPOINT,
                "key_env": "EVERYINFRA_API_KEY",
                "currency": "USD",
                "price_per_1000": 0.6944,
                "billing": "http-200-nonempty",
            }
        ],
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


def native(count=5):
    return {
        "id": "req-everyinfra-search-1",
        "tool": "web",
        "results": [
            {
                "url": f"https://example.org/{i}",
                "title": f"Result {i}",
                "snippet": "text",
                "published": "2026-12-01",
            }
            for i in range(count)
        ],
        "billing": {"charged": True, "charged_usd": 0.000694},
    }


class EveryInfraSearchContracts(unittest.TestCase):
    def test_request_uses_web_tool_and_top_k(self):
        query = 'site:docs.python.org "asyncio" 中文'
        self.assertEqual(
            request_body("everyinfra", {"query": query}, {"top_k": 5}),
            {"tool": "web", "params": {"q": query, "num": 5}},
        )
        self.assertFalse(adapter_for("everyinfra").provider_default_limit)
        self.assertEqual(adapter_for("everyinfra").http_method, "POST")

    def test_source_domains_use_the_same_site_operators_as_other_serp_arms(self):
        case = {"query": "a source query", "source": "github", "domains": ["github.com", "gist.github.com"]}
        body = request_body("everyinfra", case, {"top_k": 5})
        self.assertEqual(body["tool"], "web")
        self.assertEqual(body["params"]["q"], "a source query (site:github.com OR site:gist.github.com)")
        self.assertEqual(body["params"]["num"], 5)

    def test_location_option_follows_query_language_policy(self):
        options = {"location": "US"}
        english = {"query": "q", "language": "en"}
        chinese = {"query": "问题", "language": "zh"}
        policy = {"top_k": 5, "locale_policy": "query-language/1"}
        self.assertEqual(
            request_body("everyinfra", english, policy, options),
            {"tool": "web", "params": {"q": "q", "num": 5, "location": "US"}},
        )
        self.assertEqual(
            request_body("everyinfra", chinese, policy, options),
            {"tool": "web", "params": {"q": "问题", "num": 5}},
        )
        with self.assertRaises(ValueError):
            request_body("everyinfra", english, policy, {"unsupported": "x"})

    def test_normalizes_results_published_date_and_slot_cutoff(self):
        rows = normalize(native(8), "everyinfra", 5, project_slots=True)
        self.assertEqual([r["url"] for r in rows], [f"https://example.org/{i}" for i in range(5)])
        self.assertTrue(all(r["snippet"] == "text" and r["date"] == "2026-12-01" for r in rows))
        self.assertTrue(all(not r["content"] and not r["summary"] for r in rows))
        protocol = {"top_k": 5, "normalize_top_k": True, "result_url_resolution": "request-url/2"}
        tail = native(5)
        tail["results"].append(None)
        self.assertEqual(len(normalize_response(tail, {"adapter": "everyinfra"}, protocol)), 5)

    def test_errors_and_malformed_envelopes_are_not_scored_as_empty(self):
        self.assertEqual(normalize({"id": "r", "tool": "web", "results": []}, "everyinfra", 5), [])
        failure = adapter_for("everyinfra").failure
        self.assertTrue(failure({"error": {"code": "unauthorized", "message": "Invalid API key"}}))
        self.assertFalse(failure(native(1)))
        error = {"error": {"code": "quota_exhausted", "message": "insufficient balance"}}
        for invalid in ({}, {"results": None}, {"results": [None]}, error):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                normalize(invalid, "everyinfra", 5)

    def test_no_missing_snippet_is_invented(self):
        row = normalize({"results": [{"url": "https://example.org/", "title": "Only a title"}]}, "everyinfra", 5)[0]
        self.assertEqual(row["snippet"], "")
        self.assertIsNone(row["date"])

    def test_billing_uses_http_200_nonempty(self):
        adapter = adapter_for("everyinfra")
        method = everyinfra_profile()["methods"][0]
        self.assertAlmostEqual(adapter.cost(method, 200, 0, native(2)), 0.0006944)
        self.assertEqual(adapter.cost(method, 200, 0, {"tool": "web", "results": []}), 0.0)
        self.assertEqual(adapter.cost(method, 401, 0, {"error": {"code": "unauthorized"}}), 0.0)
        self.assertEqual(
            provider_request({"adapter": "everyinfra", "endpoint": ENDPOINT}, {"tool": "web", "params": {"q": "x", "num": 5}}),
            (ENDPOINT, {"tool": "web", "params": {"q": "x", "num": 5}}),
        )

    def test_complete_matrix_runs_scores_and_builds_html_report(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            profile = everyinfra_profile()
            path = root / "input.json"
            path.write_text(json.dumps(profile), encoding="utf-8")
            calls = []

            def http(url, body=None, header=None, timeout=20):
                receipt = dict(http_status=200, elapsed_ms=1, transport_exit=0, transport_error="")
                if not url.startswith(ENDPOINT):
                    return receipt, b"reference " * 20
                self.assertEqual(header, "Authorization: Bearer test-everyinfra")
                calls.append(body)
                return receipt, json.dumps(native(5)).encode()

            with (
                patch("harness.web_search.runner.http_call", side_effect=http),
                patch("harness.web_search.runner.load_runtime_env"),
                patch.dict(os.environ, {"EVERYINFRA_API_KEY": "test-everyinfra"}),
            ):
                run(path, root / "run", certified=True)
            _, rows, receipt = load_run(root / "run")
            self.assertEqual(
                calls,
                [{"tool": "web", "params": {"q": c["query"], "num": 5}} for c in profile["cases"]],
            )
            self.assertEqual(receipt["physical_call_count"], 2)
            self.assertTrue(all(len(r["results"]) == 5 for r in rows))
            report_dir = root / "report"
            build(report_dir, source=root / "run")
            check(report_dir)
            self.assertTrue((report_dir / "index.html").is_file())


if __name__ == "__main__":
    unittest.main()
