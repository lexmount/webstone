"""External deadlines that remain effective when a browser protocol call hangs."""

from __future__ import annotations

import json
import time
from pathlib import Path


class RuntimeDeadlineExceeded(TimeoutError):
    def __init__(self, state: dict):
        self.state = state
        super().__init__(f"{state['phase']} exceeded its {state['timeout_ms']} ms budget")


def deadline_path(task_dir: Path) -> Path:
    return task_dir.parent / f".{task_dir.name}.deadline.json"


def publish_deadline(task_dir: Path, phase: str, timeout_ms: int) -> None:
    path = deadline_path(task_dir)
    state = {"phase": phase, "timeout_ms": timeout_ms, "started": time.monotonic()}
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state), encoding="utf-8")
    temporary.replace(path)


def check_deadline(task_dir: Path, started: float, task_timeout_ms: int) -> None:
    now = time.monotonic()
    overall = {"phase": "task_timeout", "timeout_ms": task_timeout_ms, "started": started}
    path = deadline_path(task_dir)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        # A completed action clears this marker while the supervisor is reading.
        state = overall
    if state["started"] + state["timeout_ms"] / 1000 > started + task_timeout_ms / 1000:
        state = overall
    if now >= state["started"] + state["timeout_ms"] / 1000:
        raise RuntimeDeadlineExceeded(state)
