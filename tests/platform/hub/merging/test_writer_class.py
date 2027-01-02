"""The passes that write a merge and a Ready are the writer class of GitHub's budget (ADR-1051, addendum of 2027-01-02).

Red on the old state: below 200 points of a window the guard held them to the reset like every other request.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.merging import jobs
from agent_hub.prflow import ready
from agent_hub.pulls.github_app import RateGuard

NOW = 1_800_000_000.0


def test_the_passes_that_write_a_merge_and_a_ready_go_on_in_the_reserve(monkeypatch: pytest.MonkeyPatch) -> None:
    guard = RateGuard()
    guard.observe(199, NOW + 600, now=NOW)
    found: list[float | None] = []

    def merges(_context: Any) -> int:
        found.append(guard.paused_until(NOW))
        return 3

    def readies(*_args: Any, **_named: Any) -> dict[str, int]:
        found.append(guard.paused_until(NOW))
        return {"done": 1}

    monkeypatch.setattr(jobs, "_execute", merges)
    monkeypatch.setattr(ready, "run_pass", readies)
    context = SimpleNamespace(pool=None, clock=lambda: None)
    assert jobs.execute(context) == 3
    assert ready.sweep(context) == {"done": 1}
    assert found == [None, None]
    assert guard.paused_until(NOW) == NOW + 600  # every other request waits, also after the passes
