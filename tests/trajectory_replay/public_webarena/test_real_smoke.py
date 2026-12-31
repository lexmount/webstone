"""Small opt-in smoke test against the real browser containers."""

from __future__ import annotations

import json
import os
import uuid

import docker
import pytest
from playwright.sync_api import sync_playwright

from harness.environments.browser import (
    cleanup_browser_runtime,
    engine_cdp_port,
    published_endpoint,
    start_browser_container,
    wait_cdp,
)
from harness.trajectory_replay.core.runner import ReplayOptions, run_replay
from harness.trajectory_replay.public_webarena.har import CdpHarRecorder
from harness.trajectory_replay.public_webarena.runner import ENGINE_IMAGES, PublicWebArenaReplay
from harness.trajectory_replay.report_inputs import replay_input_path

pytestmark = [
    pytest.mark.real_smoke,
    pytest.mark.skipif(
        os.environ.get("RUN_BROWSER_USE_SMOKE") != "1",
        reason="set RUN_BROWSER_USE_SMOKE=1 to run real browser containers",
    ),
]


@pytest.mark.parametrize("engine", ("chromium", "clearcote", "moli"))
def test_real_browser_opens_public_page_and_reads_title(engine: str, tmp_path) -> None:
    """Start the production evaluation image, connect over CDP, and use the live web."""
    client = docker.from_env()
    client.images.get(ENGINE_IMAGES[engine])
    run_id = f"smoke-{uuid.uuid4().hex[:10]}"
    network = client.networks.create(
        f"lex-webstone-{run_id}-{engine}",
        driver="bridge",
        labels={"lex.webstone.smoke": run_id},
    )
    containers = {}
    browsers = {}
    playwright = sync_playwright().start()
    try:
        container = start_browser_container(
            client,
            image=ENGINE_IMAGES[engine], cdp_port=engine_cdp_port(engine),
            engine=engine,
            run_id=run_id,
            cpus=(
                None
                if os.environ.get("BROWSER_USE_SMOKE_WITHOUT_CPU_LIMIT") == "1"
                else 1.0
            ),
            memory="1g",
            network=network.name,
        )
        containers[engine] = container
        container.reload()
        endpoint = published_endpoint(
            container,
            engine=engine,
            cdp_port=engine_cdp_port(engine),
        )
        websocket_url = wait_cdp(endpoint, timeout_seconds=30, container=container)
        browser = playwright.chromium.connect_over_cdp(websocket_url)
        browsers[engine] = browser
        page = browser.contexts[0].pages[0]
        recorder = CdpHarRecorder(page)

        response = page.goto(
            "https://example.com/",
            wait_until="domcontentloaded",
            timeout=30_000,
        )

        assert response is not None and response.ok
        assert page.title() == "Example Domain"
        second = page.context.new_page()
        recorder.ensure_pages()
        second_response = second.goto(
            "https://example.com/?tab=2",
            wait_until="domcontentloaded",
            timeout=30_000,
        )
        assert second_response is not None and second_response.ok
        assert len(recorder._sessions) == 2
        har_path = tmp_path / f"{engine}.har"
        har_summary = recorder.stop(har_path)
        entries = json.loads(har_path.read_text(encoding="utf-8"))["log"]["entries"]
        assert har_summary["entry_count"] > 0
        assert any(entry["request"]["url"] == "https://example.com/" for entry in entries)
        assert any(entry["request"]["url"] == "https://example.com/?tab=2" for entry in entries)
    finally:
        cleanup_browser_runtime(browsers, playwright, containers, {engine: network})


@pytest.mark.parametrize("engine", ("chromium", "clearcote", "moli"))
def test_real_runner_replays_one_task_and_records_resources(engine: str, tmp_path) -> None:
    """Replay one locked curated task through the runner and read its saved evidence.

    A public page needs no WebArena sites; the runner, HAR and evidence path are the same.
    """
    suite = json.loads(replay_input_path(current="curated").read_text(encoding="utf-8"))
    suite["tasks"] = [task for task in suite["tasks"] if task["id"] == "books-product-detail"]
    suite_path = tmp_path / "suite.json"
    suite_path.write_text(json.dumps(suite), encoding="utf-8")
    output = tmp_path / "run"

    run_replay(
        PublicWebArenaReplay(suite_path=suite_path),
        ReplayOptions(
            output_dir=output,
            reports_dir=output / "report",
            engines=(engine,),
            generate_report=False,
        ),
    )

    attempts = (output / "attempts.jsonl").read_text(encoding="utf-8")
    rows = [json.loads(line) for line in attempts.splitlines()]
    assert [(row["engine"], row["status"]) for row in rows[-1:]] == [(engine, "pass")]
    resource = rows[-1]["resource"]
    assert resource["cpu_ms"] > 0
    assert resource["memory_peak_bytes"] > 0
    assert resource["network_rx_bytes"] > 0
