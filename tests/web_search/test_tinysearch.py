"""TinySearch: a GET transport whose request travels as query parameters."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from harness.web_search.adapters import adapter_for
from harness.web_search.core import normalize, normalize_response, request_body
from harness.web_search.report import load_run
from harness.web_search.runner import http_call, provider_request, run

ENDPOINT = "https://api.search.tinyfish.ai"


def tinysearch_profile():
    return {"schema": "web-search/1", "title": "Synthetic TinySearch scenarios",
            "protocol": {"top_k": 5, "normalize_top_k": True, "result_url_resolution": "request-url/2", "rounds": 1, "score_round": 0,
                         "concurrency": 1, "server_timeout_ms": 1000, "client_timeout_s": 2,
                         "interval_s": 0, "retry": False, "order": "complete provider batches",
                         "max_calls_per_method": 2},
            "methods": [{"id": "tinysearch", "label": "TinySearch", "adapter": "tinysearch",
                         "endpoint": ENDPOINT, "key_env": "TINYSEARCH_API_KEY", "currency": "USD", "price_per_1000": None,
                         "billing": "unknown"}],
            "cases": [{"id": f"fixture-{i}", "query": f"Synthetic query {i}", "family": "web",
                       "language": "en", "origin": "Synthetic fixture",
                       "anchors": [f"https://reference.invalid/{i}"]} for i in range(2)]}


def native(count=10):
    return {"query": "q", "page": 0, "total_results": count,
            "results": [{"position": i + 1, "url": f"https://example.org/{i}", "title": str(i),
                         "snippet": "text", "site_name": "example.org", "date": "2026-12-01"}
                        for i in range(count)]}


class TinySearchContracts(unittest.TestCase):
    def test_query_is_sent_verbatim_without_a_result_count(self):
        query = 'site:docs.python.org "asyncio" 中文'
        self.assertEqual(request_body("tinysearch", {"query": query}, {"top_k": 5}), {"query": query})
        self.assertTrue(adapter_for("tinysearch").provider_default_limit)

    def test_source_domains_use_the_same_site_operators_as_other_serp_arms(self):
        case = {"query": "a source query", "source": "github", "domains": ["github.com", "gist.github.com"]}
        body = request_body("tinysearch", case, {"top_k": 5})
        self.assertEqual(body["query"], request_body("serper", case, {"top_k": 5})["q"])
        self.assertEqual(set(body), {"query"})

    def test_locale_options_follow_the_query_language_policy(self):
        options = {"location": "US", "language": "en"}
        english = {"query": "q", "language": "en"}
        chinese = {"query": "问题", "language": "zh"}
        policy = {"top_k": 5, "locale_policy": "query-language/1"}
        self.assertEqual(request_body("tinysearch", english, policy, options), {"query": "q", **options})
        self.assertEqual(request_body("tinysearch", chinese, policy, options), {"query": "问题"})
        with self.assertRaises(ValueError):
            request_body("tinysearch", english, policy, {"count": "10"})

    def test_only_first_five_results_count_in_native_order(self):
        rows = normalize(native(), "tinysearch", 5, project_slots=True)
        self.assertEqual([r["url"] for r in rows], [f"https://example.org/{i}" for i in range(5)])
        self.assertTrue(all(r["snippet"] == "text" and r["date"] == "2026-12-01" for r in rows))
        self.assertTrue(all(not r["content"] and not r["summary"] for r in rows))
        protocol = {"top_k": 5, "normalize_top_k": True, "result_url_resolution": "request-url/2"}
        tail = native(5)
        tail["results"].append(None)
        self.assertEqual(len(normalize_response(tail, {"adapter": "tinysearch"}, protocol)), 5)

    def test_errors_and_malformed_envelopes_are_not_scored_as_empty(self):
        self.assertEqual(normalize({"results": []}, "tinysearch", 5), [])
        failure = adapter_for("tinysearch").failure
        self.assertTrue(failure({"error": {"code": "QUOTA"}}))
        self.assertFalse(failure(native(1)))
        error = {"error": {"code": "INVALID_API_KEY", "message": "Invalid API key", "request_id": "r"}}
        for invalid in ({}, {"results": None}, {"results": [None]}, error):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                normalize(invalid, "tinysearch", 5)

    def test_no_missing_snippet_is_invented(self):
        row = normalize({"results": [{"url": "https://example.org/", "title": "Only a title"}]}, "tinysearch", 5)[0]
        self.assertEqual(row["snippet"], "")

    def test_get_adapters_encode_the_payload_and_post_adapters_are_unchanged(self):
        url, body = provider_request({"adapter": "tinysearch", "endpoint": ENDPOINT},
                                     {"query": "a & b", "include_domains": "github.com"})
        self.assertIsNone(body)
        self.assertEqual(parse_qs(urlsplit(url).query), {"query": ["a & b"], "include_domains": ["github.com"]})
        self.assertEqual(provider_request({"adapter": "serper", "endpoint": "https://s.invalid/search"}, {"q": "x"}),
                         ("https://s.invalid/search", {"q": "x"}))
        self.assertEqual(adapter_for("tinysearch").http_method, "GET")
        self.assertEqual(adapter_for("serper").http_method, "POST")

    def test_a_credentialed_get_does_not_follow_redirects(self):
        commands = []

        def fake_run(command, **kwargs):
            commands.append((command, kwargs["input"]))
            return subprocess.CompletedProcess(command, 0, stdout="200 0.1 0.2 0 0 0 10", stderr="")

        with patch("harness.web_search.runner.subprocess.run", side_effect=fake_run):
            http_call(ENDPOINT + "?query=q", None, "X-API-Key: test-key", 2)
            http_call("https://reference.invalid/0", timeout=2)
        credentialed, reference = commands
        self.assertNotIn("--location", credentialed[0])
        self.assertNotIn("test-key", " ".join(credentialed[0]))
        self.assertIn("test-key", credentialed[1])
        self.assertIn("--location", reference[0])

    def test_complete_matrix_runs_with_native_authentication(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            profile = tinysearch_profile()
            path = root / "input.json"
            path.write_text(json.dumps(profile), encoding="utf-8")
            calls = []

            def http(url, body=None, header=None, timeout=20):
                receipt = dict(http_status=200, elapsed_ms=1, transport_exit=0, transport_error="")
                if not url.startswith(ENDPOINT):
                    return receipt, b"reference " * 20
                self.assertIsNone(body)
                self.assertEqual(header, "X-API-Key: test-tinysearch")
                calls.append(parse_qs(urlsplit(url).query))
                return receipt, json.dumps(native()).encode()

            with patch("harness.web_search.runner.http_call", side_effect=http), \
                    patch("harness.web_search.runner.load_runtime_env"), \
                    patch.dict(os.environ, {"TINYSEARCH_API_KEY": "test-tinysearch"}):
                run(path, root / "run", certified=True)
            _, rows, receipt = load_run(root / "run")
            self.assertEqual(calls, [{"query": [c["query"]]} for c in profile["cases"]])
            self.assertEqual(receipt["physical_call_count"], 2)
            self.assertTrue(all(len(r["results"]) == 5 for r in rows))


if __name__ == "__main__":
    unittest.main()
