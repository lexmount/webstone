"""The live Web Fetch boundary accepts a single Markdown answer."""

from lexbench_webfetch.response_input import check_document

CALL_SECONDS = 45


def applies(cases):
    """Scope selection survives diagnostic slicing and a new dataset revision."""
    return any(
        getattr(c, "content_scopes", None)
        or getattr(c, "scoring_scope", None) in ("main", "full", "both")
        for c in cases
    )


def validate_requests(provider, cases, timeout, runs):
    from harness.web_fetch.native_routes import native_input

    if timeout != CALL_SECONDS or runs != 1:
        raise ValueError("LB-WF requires one run and a common 45-second deadline")
    config = provider.config
    if any(
        key in config
        for key in (
            "dataset",
            "dataset_sha256",
            "dataset_path",
            "dataset_revision",
            "case_options",
            "per_url",
            "per_case",
            "selectors",
            "wait_selector",
            "inject_script",
            "native_metadata",
            "node_html_markdown_path",
            "scrape_selectors",
            "retrieval_hints",
            "per_domain",
            "url_overrides",
            "case_overrides",
        )
    ) or config.get("auto_bypass_challenge"):
        raise ValueError("LB-WF accepts only category settings and benchmark-owned inputs")
    categories = {
        "web",
        "dynamic",
        "articles",
        "challenge",
        "risk_control",
        "document",
        "web_media",
        "media_file",
    }
    for key in ("category_options", "native_arguments_by_category"):
        overrides = config.get(key, {})
        if not isinstance(overrides, dict) or set(overrides) - categories:
            raise ValueError("Unknown LB-WF category")
    for case in cases:
        request = native_input(case)
        if case.task_kind == "file":
            continue
        if getattr(provider, "check_markdown_request", None):
            provider.check_markdown_request(request, timeout)
            continue
        if not config.get("uniform_native_parameters"):
            raise ValueError("LB-WF requires fixed native parameters and raw answer evidence")
        route = provider.native_route(request)
        budget = int(timeout * 1000)
        if route.transport == "cli":
            argv = provider.native_cli_command(request)
            if (
                argv.count("--dump") != 1
                or argv[argv.index("--dump") + 1 : argv.index("--dump") + 2] != ["markdown"]
                or argv.count("--timeout-ms") != 1
                or argv[argv.index("--timeout-ms") + 1 : argv.index("--timeout-ms") + 2]
                != [str(budget)]
            ):
                raise ValueError("LB-WF requires native Markdown and the shared CLI deadline")
        elif route.transport == "jsonl":
            payload = provider.native_worker_request(request, timeout)
            options = payload.get("arguments", payload)
            if options.get("format") != "markdown" or options.get("timeout_ms") != budget:
                raise ValueError("LB-WF requires native Markdown and the shared request deadline")


def verify_delivery(result):
    """Only the original final answer is eligible. Existing projection checks still run."""
    from harness.web_fetch.native_projection import SCORE_ANSWER_FIELDS

    meta = result.metadata
    if result.files or any(meta.get(k) for k in SCORE_ANSWER_FIELDS):
        raise ValueError("Ancillary fields cannot supplement the Markdown answer")
    if not result.content and not result.ok:
        return
    fmt = meta.get("output") or meta.get("answer_format")
    if not fmt:
        fmt = meta.get("native_answer_projection", {}).get("answer_format")
    check_document(result.content, fmt)
    meta["answer_format"] = "markdown"
    meta["delivery_contract"] = "converted-markdown/1" if meta.get("converter") else "native-markdown/1"
