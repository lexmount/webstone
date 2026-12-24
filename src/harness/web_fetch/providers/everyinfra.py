"""EveryInfra hosted URL-only read adapter reusing ``HostedFetchProvider``."""
from __future__ import annotations

from harness.http_client import inner_timeout_budget
from harness.web_fetch.native_projection import json_object
from harness.web_fetch.native_routes import encode_http_target_url, url_input_slot
from harness.web_fetch.providers.hosted_fetch import _ReaderProvider


class EveryInfraFetchProvider(_ReaderProvider):
    """Hosted URL-only Markdown fetch via ``POST /api/v1/search`` (``tool="read"``)."""

    endpoint = "https://api.everyinfra.com/api/v1/search"
    route_fields = ("results[].content", "results[].title", "results[].url")
    content_field = "content"
    title_field = "title"
    final_url_field = "url"
    retain_service_error = True

    def native_http_arguments(self, case, timeout):
        budget = inner_timeout_budget(timeout, native_default=True)
        output_format = self.config.get("output_format", "markdown")
        if output_format != "markdown":
            raise ValueError("This adapter requires markdown output")
        body = {"tool": "read", "params": {"url": encode_http_target_url(case.url)}}
        headers = {"Authorization": f"Bearer {self.config.get('api_key', '')}"}
        return self.config.get("endpoint", self.endpoint), self.native_http_options(body, headers, budget)

    def normalize_native_http_body(self, body, case) -> bool:
        params = body.get("params")
        if not isinstance(params, dict) or set(body) != {"tool", "params"} or body.get("tool") != "read":
            return False
        return url_input_slot(params, case)

    def _answer(self, payload):
        results = payload.get("results")
        if isinstance(results, list) and results:
            return json_object(results[0])
        return {}

    def _read_response(self, response, case, metadata, native_file_delivery, output_format):
        content, status, final_url, title, malformed, service_error, files, payload = super()._read_response(
            response, case, metadata, native_file_delivery, output_format
        )
        if isinstance(payload, dict) and payload.get("results") == [] and not service_error:
            malformed = False
        return content, status, final_url, title, malformed, service_error, files, payload

    @classmethod
    def native_answer_selection(cls, selection):
        """Pre-call answer selection; part of the frozen policy identity."""
        payload = selection.payload
        results = payload.get("results")
        first = json_object(results[0]) if isinstance(results, list) and results else {}
        has_content = selection.successful_http and isinstance(first.get(cls.content_field), str)
        return {
            "schema_version": 2,
            "content_pointer": ["results", 0, cls.content_field],
            "content_format": "text" if has_content else "empty",
            "optional_content": True,
            "result_fields": {
                key: {"pointer": ["results", 0, source], "format": "text_or_none"}
                for key, source in (("title", cls.title_field), ("final_url", cls.final_url_field))
                if source
            },
        }
