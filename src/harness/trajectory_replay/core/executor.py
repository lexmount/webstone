"""Executor helpers shared by both Trajectory Replay tracks.

Each track keeps its own ``execute_steps``: their action vocabularies, timeout
budgets and target resolution differ, and those differences are action semantics.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Iterator
from typing import Any


def body_text(page: Any, timeout: int, limit: int) -> str:
    return page.locator("body").first.inner_text(timeout=timeout)[:limit]


def text_wait_timeouts(
    timeout_ms: int, *, before_read: Callable[[], None] | None = None
) -> Iterator[int]:
    """Share one deadline across locator attachment and subsequent text reads."""
    deadline = time.monotonic() + timeout_ms / 1_000
    while time.monotonic() < deadline:
        if before_read is not None:
            before_read()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        # Playwright treats zero as an unlimited wait.
        yield max(1, int(remaining * 1_000))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.05, remaining))


def text_content(locator: Any, call: dict[str, Any], timeout: int) -> str:
    expected = call.get("wait_for_text")
    if not isinstance(expected, str):
        return locator.text_content(timeout=timeout) or ""

    wait_timeout = min(timeout, int(call.get("wait_timeout_ms", 5_000)))
    text = ""
    for remaining in text_wait_timeouts(wait_timeout):
        text = locator.text_content(timeout=remaining) or ""
        if text.strip() == expected:
            return text
    raise TimeoutError(
        f"{call.get('selector') or call.get('target')} did not become {expected!r}; "
        f"last value was {text!r}"
    )


def actionability_probe(page: Any, selector: str) -> dict[str, Any]:
    """Capture post-failure DOM/actionability evidence without affecting scoring."""
    return page.evaluate(
        """selector => {
          const element = document.querySelector(selector);
          if (!element) return {found: false};
          const style = getComputedStyle(element);
          const rect = element.getBoundingClientRect();
          return {
            found: true,
            connected: element.isConnected,
            disabled: Boolean(element.disabled),
            ariaDisabled: element.getAttribute('aria-disabled'),
            display: style.display,
            visibility: style.visibility,
            opacity: style.opacity,
            pointerEvents: style.pointerEvents,
            rect: {x: rect.x, y: rect.y, width: rect.width, height: rect.height},
            clientRectCount: element.getClientRects().length,
            text: (element.textContent || '').trim().slice(0, 500)
          };
        }""",
        selector,
    )


def judge_outputs(
    outputs: dict[str, str], assertions: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for assertion in assertions:
        name = str(assertion.get("output") or "")
        actual = outputs.get(name, "")
        expected = assertion.get("equals")
        passed = isinstance(expected, str) and actual == expected
        checks.append(
            {
                "output": name,
                "kind": "exact string equality",
                "expected": expected,
                "actual": actual,
                "passed": passed,
            }
        )
    return checks


def validate_outputs(outputs: dict[str, str], assertions: Iterable[dict[str, Any]]) -> list[str]:
    failures: list[str] = []
    for check in judge_outputs(outputs, assertions):
        if not check["passed"]:
            failures.append(
                f"{check['output']} exact mismatch: expected {check['expected']!r}, "
                f"got {check['actual']!r}"
            )
    return failures
