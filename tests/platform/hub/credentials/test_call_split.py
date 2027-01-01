"""A timed call over the maximum names what it waited for (`login_timing.slowest_sent`, `split`)."""

from __future__ import annotations

import time
from typing import Any

import pytest

from agent_hub.http import timing
from tests.platform.hub.credentials import login_timing


def test_a_call_over_the_bound_prints_its_statements_and_commits(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(login_timing, "TRIES", 2)
    passed: list[float] = []

    def before(query: Any, seconds: float, *, command: bool = False, fixed: timing.Shape | None = None) -> None:
        passed.append(seconds)

    # the statements of this test are made up: the hub's own measure, whose guard fails a slow one, never sees them
    monkeypatch.setattr(timing, "statement_done", before)

    def call(wait: float) -> None:
        timing.statement_done("SELECT 1", 0.002)
        timing.statement_done("COMMIT", wait, command=True)
        time.sleep(wait)

    wait = 1.1 * login_timing.BOUND
    waits = iter([0.0, wait])
    assert login_timing.slowest_sent(lambda: next(waits), call) >= wait
    printed = capsys.readouterr().out
    assert printed.count("over the bound") == 1  # the quick call prints nothing
    assert f"2 statements {wait * 1000 + 2:.1f} ms, of them 1 COMMIT {wait * 1000:.1f} ms, the rest" in printed
    assert printed.index(f"  {wait * 1000:.1f} ms COMMIT") < printed.index("  2.0 ms SELECT")
    assert "machine: " in printed
    assert timing.statement_done is before
    assert passed == [0.002, 0.0, 0.002, wait]  # each went on to the measure that was there
