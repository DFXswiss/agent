"""The garbage collector of the test process scans only what the running test builds.

A full collection walks every object of the process and stops all its threads. The heap of a test worker holds the
package, the test files and what every earlier test left, so one full collection there took 90 to 120 ms, and it fell
into whichever hub statement was being timed: a statement the server had answered at once went over the budget of 100 ms
(`tests/platform/hub/statement_budget.py`). The served hub does not work like that: it collects once and freezes what
its start built, right before it serves (`agent_hub.app.freeze_start_heap`, ADR-1300). `Plugin` does the same for every
test of the platform run, before its first fixture is set up, because statements run in the fixtures too:
`gc.collect()`, then `gc.freeze()`. The collector then walks what the test itself builds, as in a hub that serves. It is
not switched off, no time is taken out of a statement, and the guard still names the collections inside a slow one.

**Once per file the whole heap, else what is new.** Objects that are frozen stay frozen, so the collection before a test
walks only what was built since the test before it: a few milliseconds. Unfreezing for every test would walk the
whole heap every time. But the collector never frees a frozen object that is part of a cycle: what a fixture of a module
kept over several tests and dropped at its end (a running hub is such a cycle) would stay until the process ends. So the
first test of another file unfreezes first (`Plugin.settle`), and the collection that follows frees all of it.

A test marked `timing` freezes once more right before its call (`freeze`, `pytest_runtest_call` of
`tests/platform/conftest.py`), so its bounds do not depend on what its fixtures seeded, and everything is unfrozen after
its teardown: the next test starts with a collection of the whole heap.

The run says at its end how long the longest collection inside a test was, which test it was, and what the
collections before the tests cost (`Plugin.pytest_terminal_summary`), also for the workers of pytest-xdist."""

from __future__ import annotations

import gc
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

from tests.platform.hub import statement_budget

PLUGIN = "heap"
"""The name `tests/platform/conftest.py` registers `Plugin` under."""
FIGURES = "platform_heap"
"""The key of a worker's figures in its `workeroutput`."""


def freeze() -> float:
    """Collect, then move every object that is left into the permanent generation, which no collection walks; the
    seconds it took. This collection is not the test's own, so it does not count as its longest one."""
    longest = statement_budget.LONGEST[0]
    begun = time.perf_counter()
    gc.collect()
    gc.freeze()
    statement_budget.LONGEST[0] = longest
    return time.perf_counter() - begun


class Plugin:
    """The hooks for every test of the platform run (module docstring)."""

    def __init__(self) -> None:
        self.file: Path | None = None
        """The file of the test before."""
        self.tests = 0
        self.seconds = 0.0
        """What the collections before the tests took."""
        self.longest = 0.0
        """The seconds of the longest collection inside a test."""
        self.where = ""
        """The test it was in."""

    def settle(self, file: Path) -> None:
        """Collect and freeze before a test of `file`: everything when the test before was of another file."""
        if file != self.file:
            gc.unfreeze()
            self.file = file
        self.seconds += freeze()
        self.tests += 1

    def add(self, longest: float, where: str) -> None:
        if longest > self.longest:
            self.longest, self.where = longest, where

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_protocol(self, item: pytest.Item) -> Generator[None, Any, Any]:
        """Around the setup, the call and the teardown of a test."""
        self.settle(item.path)
        statement_budget.LONGEST[0] = 0.0
        try:
            return (yield)
        finally:
            self.add(statement_budget.LONGEST[0], item.nodeid)

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        """A worker of pytest-xdist hands its figures to the controller."""
        output = getattr(session.config, "workeroutput", None)
        if isinstance(output, dict):
            output[FIGURES] = [self.tests, self.seconds, self.longest, self.where]

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: object, error: object) -> None:
        """The controller adds the figures of a worker that ended; one that crashed left none."""
        found = getattr(node, "workeroutput", {}).get(FIGURES)
        if found is not None:
            tests, seconds, longest, where = found
            self.tests += tests
            self.seconds += seconds
            self.add(longest, where)

    @pytest.hookimpl(tryfirst=True)
    def pytest_terminal_summary(self, terminalreporter: pytest.TerminalReporter) -> None:
        """One line, before the statements over the budget."""
        if self.tests:
            terminalreporter.write_line(
                f"longest garbage collection inside a test: {self.longest * 1000:.1f} ms [{self.where or 'none'}];"
                f" collections before {self.tests} tests: {self.seconds:.1f} s"
            )
