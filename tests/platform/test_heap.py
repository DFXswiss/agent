"""The collector of the test process scans only what the running test builds (`tests/platform/heap.py`)."""

from __future__ import annotations

import gc
import os
import re
import subprocess
import sys
import textwrap
import weakref
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.platform import conftest as platform_conftest
from tests.platform import heap
from tests.platform.hub import statement_budget


class Node:
    """An object only the collector frees once nothing outside refers to it: it refers to itself."""

    def __init__(self) -> None:
        self.itself = self


def walked(wanted: object) -> bool:
    """A collection walks `wanted`: it lies in a generation, not among the frozen objects."""
    return any(found is wanted for found in gc.get_objects())


def test_the_heap_is_frozen_before_a_test_and_freed_with_the_next_file() -> None:
    """Before a test of the same file only the new objects are collected and frozen, so a frozen cycle that nothing
    refers to stays; the first test of another file unfreezes, and the collection frees it."""
    plugin = heap.Plugin()
    plugin.settle(Path("a.py"))
    kept = Node()
    gone = weakref.ref(kept)
    assert walked(kept)
    plugin.settle(Path("a.py"))
    assert not walked(kept)
    del kept
    plugin.settle(Path("a.py"))
    assert gone() is not None
    plugin.settle(Path("b.py"))
    assert gone() is None
    assert plugin.tests == 4
    assert plugin.seconds > 0


def test_a_collection_before_a_test_is_not_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """`LONGEST` keeps the longest collection of the test itself, whatever its length."""
    monkeypatch.setattr(statement_budget, "LONGEST", [0.0])
    assert heap.freeze() > 0
    assert statement_budget.LONGEST == [0.0]
    gc.collect()
    assert statement_budget.LONGEST[0] > 0


def test_a_timing_test_is_frozen_before_its_call_and_nothing_after_its_teardown(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What its fixtures seeded is frozen while it is measured, through its teardown, and collected before the next."""
    monkeypatch.setattr(platform_conftest, "hard_limit", lambda item: 0.0)
    config = SimpleNamespace(stash=pytest.Stash())
    marked = SimpleNamespace(config=config, get_closest_marker=lambda name: name == "timing" or None)
    item = cast(pytest.Item, marked)
    try:
        protocol = platform_conftest.pytest_runtest_protocol(item)
        next(protocol)
        seeded = Node()
        call = platform_conftest.pytest_runtest_call(item)
        next(call)
        assert not walked(seeded)
        assert next(call, None) is None
        assert not walked(seeded)
        assert next(protocol, None) is None
        assert walked(seeded)
    finally:  # the protocol above ended the second stage of this test's own limit
        platform_conftest.arm_backstop(request.config)


def test_the_run_sums_its_workers_and_names_the_longest_collection() -> None:
    """A worker hands its figures over at its end; a worker that crashed has none."""
    worker = heap.Plugin()
    worker.tests, worker.seconds = 3, 0.25
    worker.add(0.0204, "t.py::slow")
    worker.add(0.001, "t.py::quick")
    config = SimpleNamespace(workeroutput={})
    worker.pytest_sessionfinish(cast(pytest.Session, SimpleNamespace(config=config)))
    controller = heap.Plugin()
    controller.pytest_testnodedown(SimpleNamespace(workeroutput=config.workeroutput), None)
    controller.pytest_testnodedown(SimpleNamespace(workeroutput={heap.FIGURES: [2, 0.25, 0.01, "t.py::other"]}), None)
    controller.pytest_testnodedown(SimpleNamespace(), "crashed")
    controller.pytest_sessionfinish(cast(pytest.Session, SimpleNamespace(config=SimpleNamespace())))
    written: list[str] = []
    reporter: Any = SimpleNamespace(write_line=written.append)
    controller.pytest_terminal_summary(reporter)
    heap.Plugin().pytest_terminal_summary(reporter)  # a run without a test says nothing
    assert written == [
        "longest garbage collection inside a test: 20.4 ms [t.py::slow]; collections before 5 tests: 0.5 s"
    ]


@pytest.mark.parametrize(("blocked", "platform"), [(True, True), (False, True), (True, False)])
def test_a_run_without_the_plugin_freezes_what_the_collection_loaded(blocked: bool, platform: bool) -> None:
    """The light check runs without the plugin (`-p no:heap`): its heap is frozen once, before the first test. Every
    other run keeps its own way, and the legacy run its heap."""
    loaded = Node()
    config = SimpleNamespace(
        inipath=platform_conftest.PLATFORM_INI if platform else Path("pytest.ini"),
        pluginmanager=SimpleNamespace(is_blocked=lambda name: blocked and name == heap.PLUGIN),
    )
    platform_conftest.pytest_collection_finish(cast(pytest.Session, SimpleNamespace(config=config)))
    assert walked(loaded) == (not (blocked and platform))


PROBE = textwrap.dedent(
    """
    import gc

    import pytest

    BUILT = [[]]


    def walked(wanted):
        return any(found is wanted for found in gc.get_objects())


    @pytest.fixture
    def in_setup():
        return walked(BUILT)


    def test_the_first(in_setup):
        assert not in_setup
        assert not walked(BUILT)
        own = [[]]
        assert walked(own)
        BUILT.append(own)


    def test_the_second(in_setup):
        assert not in_setup
        assert not walked(BUILT[1])
        gc.collect()
    """
)


@pytest.mark.parametrize("workers", ["0", "1"])
def test_every_test_of_the_platform_run_starts_frozen_before_its_setup(tmp_path: Path, workers: str) -> None:
    """A run of its own with the platform's root conftest, in one process and with a worker."""
    probe = tmp_path / "test_probe.py"
    probe.write_text(PROBE)
    root = statement_budget.HUB_TESTS.parents[2]
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-c", str(platform_conftest.PLATFORM_INI), "--rootdir", str(tmp_path),
         "-p", "tests.platform.conftest", "-p", "no:cacheprovider", "-n", workers, "-q", str(probe)],
        cwd=root, env={**os.environ, "PYTHONPATH": os.pathsep.join([str(root), os.environ.get("PYTHONPATH", "")])},
        capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stdout + done.stderr
    assert "2 passed" in done.stdout
    line = r"longest garbage collection inside a test: \d+\.\d ms \[test_probe\.py::\w+\]; collections before 2 tests: "
    assert re.search(line, done.stdout), done.stdout
