"""Root fixtures of the platform suites. Component conftests live in tests/platform/<component>/ (ADR-027 §6)."""

from __future__ import annotations

import faulthandler
import gc
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from coverage import Coverage

from agent_hub import features, github_access
from agent_runner import hub_binding
from tests.platform import feature_switches, heap, timing_guard
from tests.platform.hub import statement_budget
from tests.platform.runner import decided

# A thread a test starts has ended with the test's teardown (HOT-15, E-19): the hooks of the class check.
from tests.platform.threadcheck import pytest_fixture_setup, pytest_runtest_setup, pytest_runtest_teardown

__all__ = ["pytest_fixture_setup", "pytest_runtest_setup", "pytest_runtest_teardown"]


REPO_ROOT = Path(__file__).resolve().parents[2]
PLATFORM_INI = Path(__file__).resolve().with_name("pytest.ini")
XDIST_WORKER = "PYTEST_XDIST_WORKER"
PORT_BASE = "WP_PORT_BASE"
# Hard limits per test (FIX-01, pytest-timeout with `timeout = 180` in pytest.ini). Suites that run only on request and
# drive real VMs or real services get a longer limit (their single tests and session fixtures legitimately take
# minutes); an explicit `pytest.mark.timeout` always wins.
LONG_SUITES = {"atk": 3600.0, "vm": 1800.0, "live": 1800.0}
# The second stage: a test still running this long after its limit (the signal of pytest-timeout fired once and did not
# end it - a background task swallowed it, a teardown waits on the hung work, a C call holds the interpreter) ends its
# process with the tracebacks of every thread. A worker of pytest-xdist is then reported as crashed and replaced; a
# single process ends the run. Either way the run ends instead of blocking.
BACKSTOP_S = 120.0


def pytest_configure(config: pytest.Config) -> None:
    """Parallel workers (pytest-xdist) take ephemeral loopback ports instead of the work package's fixed range.

    Fixtures that serve on `WP_PORT_BASE + offset` fall back to an ephemeral port (or port 0) without the variable,
    as in CI; several workers would otherwise bind the same port of the 20-port range. One process keeps the range.
    """
    if os.environ.get(XDIST_WORKER):
        os.environ.pop(PORT_BASE, None)
    # a duplicate of the real stderr: during a test the capture plugin has redirected fd 2 to a temporary file
    config.stash[BACKSTOP_FD] = os.dup(sys.stderr.fileno())
    budget_plugin(config)


BACKSTOP_FD = pytest.StashKey[int]()


def pytest_unconfigure(config: pytest.Config) -> None:
    fd = config.stash.get(BACKSTOP_FD, None)
    if fd is not None:
        os.close(fd)


def pytest_collection_finish(session: pytest.Session) -> None:
    """A run without the plugin of `tests/platform/heap.py` (`-p no:heap`, the light check) freezes the heap once, when
    every test file is loaded. Else each full collection in a test walks all of them again, which took the tests that
    parse the whole repository about a tenth longer."""
    if session.config.inipath == PLATFORM_INI and session.config.pluginmanager.is_blocked(heap.PLUGIN):
        heap.freeze()


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """A test marked `timing` that the search of the files (`timing_files`) misses stops the run
    (`timing_guard.check`), before the marker expression deselects anything. Then the tests marked `volume` leave
    every run whose `-m` does not name them (`deselect_volume`), and the longer hard limit of the request-only suites
    (`LONG_SUITES`) applies where no explicit limit is set.

    The guard checks the platform run (`-c tests/platform/pytest.ini`) only: this hook also sees the items of the legacy
    run (plain `pytest`), which collects no platform suite (`pytest_ignore_collect`) and whose own tests the
    search does not cover. The tests marked `volume` leave every run, the legacy one too.

    Every test marked `timing` is skipped outside a measuring run of the response times
    (`timing_guard.skip_time_bounds`, docs/a38.md, ADR-3753): a test of the software never fails for a time over a
    bound."""
    if config.inipath == PLATFORM_INI:
        timing_guard.check(config, items)
    timing_guard.skip_time_bounds(config, items)
    deselect_volume(config, items)
    for item in items:
        if item.get_closest_marker("timeout") is not None:
            continue
        for marker, limit in LONG_SUITES.items():
            if item.get_closest_marker(marker) is not None:
                item.add_marker(pytest.mark.timeout(limit))
                break


VOLUME = "volume"
"""The marker of the test of the hub calls at a volume like production's (`tests/platform/hub/volume`, ADR-1191 section
7): it builds millions of rows and needs the machine alone, so it runs only where `-m` names it (`make
platform-volume`), never in a shard or `make platform-ci`."""


def deselect_volume(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Deselect the tests marked `VOLUME` unless the marker expression names it."""
    if VOLUME in (config.getoption("markexpr", "") or ""):
        return
    volume = [item for item in items if item.get_closest_marker(VOLUME) is not None]
    if volume:
        config.hook.pytest_deselected(items=volume)
        items[:] = [item for item in items if item.get_closest_marker(VOLUME) is None]


def hard_limit(item: pytest.Item) -> float:
    """The limit of pytest-timeout for `item`: its marker, else `--timeout`, else the ini value (0: none)."""
    marker = item.get_closest_marker("timeout")
    if marker is not None and marker.args:
        return float(marker.args[0])
    option = item.config.getoption("timeout", None)
    if option is not None:
        return float(option)
    try:
        return float(item.config.getini("timeout") or 0)
    except ValueError:  # pytest-timeout is not installed (an environment without the platform-test extra)
        return 0.0


BACKSTOP_AT = pytest.StashKey[float]()


def arm_backstop(config: pytest.Config) -> None:
    """(Re-)arm the second stage for the rest of the time until the deadline of the running test."""
    deadline = config.stash.get(BACKSTOP_AT, 0.0)
    if deadline > 0:
        left = max(deadline - time.monotonic(), 1.0)
        faulthandler.dump_traceback_later(left, exit=True, file=config.stash[BACKSTOP_FD])


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item) -> Iterator[None]:
    """Arm the second stage (`BACKSTOP_S` after the hard limit) for the whole protocol of the test. After the teardown
    of a test marked `timing` nothing stays frozen (`pytest_runtest_call`): what it seeded is collected."""
    limit = hard_limit(item)
    item.config.stash[BACKSTOP_AT] = time.monotonic() + limit + BACKSTOP_S if limit > 0 else 0.0
    arm_backstop(item.config)
    try:
        yield
    finally:
        item.config.stash[BACKSTOP_AT] = 0.0
        faulthandler.cancel_dump_traceback_later()
        if item.get_closest_marker("timing") is not None:
            gc.unfreeze()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    """A test marked `timing` asserts wall-clock bounds, and coverage tracing slows the measured code several times
    (CONTRIBUTING, "Tests marked `timing`"): its call runs without the tracer of `coverage run`, which goes on with the
    next test. Only a measuring run of the response times runs these tests (ADR-3753), no job of CI, so never next to
    the other xdist workers of a shard, whose load decided their bounds (run 49555973701).

    Its call also starts with the objects that the tests before it left in this worker, and its own fixtures, frozen
    (`heap.freeze`): the collector then scans only what the call itself makes, as a process of its own would, instead
    of the heap of every earlier test of the worker (measured on 8 December: the summary of 200 subscriptions took
    1.3-1.6 s in a process of its own, 2.9 s in a worker of a whole shard). Every other test of the platform run starts
    frozen before its setup (`tests/platform/heap.py`)."""
    tracer = untraced_timing(item)
    if item.get_closest_marker("timing") is not None:
        heap.freeze()
    try:
        yield
    finally:
        if tracer is not None:
            tracer.start()


def untraced_timing(item: pytest.Item) -> Coverage | None:
    """The tracer of this process, stopped, when `item` is marked `timing` and runs under coverage; else None."""
    if item.get_closest_marker("timing") is None:
        return None
    tracer = Coverage.current()
    if tracer is not None:
        tracer.stop()
    return tracer


@pytest.hookimpl(trylast=True)
def pytest_exception_interact(node: pytest.Item | pytest.Collector) -> None:
    """pytest's faulthandler plugin cancels every pending dump when a test fails (first hook); a hard-limit failure is
    exactly when the second stage must stay armed, so arm it again for the time that is left."""
    arm_backstop(node.config)


@pytest.fixture(scope="session", autouse=True)
def test_feature_file(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """The feature file of every test hub (`tests/platform/feature_switches.py`): a hub configuration that would read
    the shipped `src/agent_hub/features.json` reads this file of the session instead, so no test depends on the
    shipped value of a switch."""
    path = feature_switches.write(tmp_path_factory.mktemp("features"))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(features, "switches", feature_switches.reading(path))
        yield path


@pytest.fixture(autouse=True)
def github_access_fresh() -> Iterator[None]:
    """Every test starts without a hub binding of the runner and without an installation of the hub process
    (ADR-1778, `agent_runner.hub_binding`, `agent_hub.github_access`): a test that loads a device's configuration or a
    hub's installation must not leave it to the next test."""
    hub_binding.unbind()
    github_access.reset()
    yield
    hub_binding.unbind()
    github_access.reset()


@pytest.fixture(autouse=True)
def hub_facts_fresh() -> Iterator[None]:
    """Every test starts without the settled answers of the facts builds and without what a reader measured waiting
    (`agent_hub.automerge.hubfacts.reset`): a build of one test must not answer another's read from its stand-in. Only
    where a test imported the module already, so no other test imports it for this."""
    _reset_hub_facts()
    yield
    _reset_hub_facts()


def _reset_hub_facts() -> None:
    module = sys.modules.get("agent_hub.automerge.hubfacts")
    if module is not None:
        module.reset()


@pytest.fixture(autouse=True)
def hub_decisions() -> Iterator[None]:
    """Every test's device runs with the hub's seeded decisions of a platform device (ADR-820, WP-00;
    `tests/platform/runner/decided.py`), as after its first device state; a test that needs others installs them, and
    none leaks to the next test."""
    decided.install()
    yield
    decided.install()


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """The checkout root of this repository."""
    return REPO_ROOT


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    """Keep the platform suites out of the legacy run (plain `pytest` with the legacy configuration).

    The legacy `testpaths = ["tests"]` would otherwise collect `tests/platform` under the legacy
    `tests/conftest.py` (autouse fixtures, legacy databases) and without the platform extras. Only a run with
    `-c tests/platform/pytest.ini` (`make platform-test`) collects these suites.
    """
    if config.inipath != PLATFORM_INI:
        return True
    return None


def budget_plugin(config: pytest.Config) -> statement_budget.Plugin | None:
    """Register the hooks of the statement budget for every test of the platform run (`-c tests/platform/pytest.ini`),
    once: a hub statement over its maximum in any platform test - also one that serves a hub in its process outside
    `tests/platform/hub` - is reported with that test, and fails it only in a measuring run of the response times
    (`statement_budget.JUDGES`, `timing_guard.measuring`; docs/a38.md, ADR-3753); the router of the timing logger
    is in place before any test file is collected. With them come the hooks that keep the collector's pauses in a test
    short (`tests/platform/heap.py`). The legacy run gets none."""
    if config.inipath != PLATFORM_INI:
        return None
    statement_budget.JUDGES = timing_guard.measuring(config)
    statement_budget.install()
    if not config.pluginmanager.has_plugin(heap.PLUGIN):
        config.pluginmanager.register(heap.Plugin(), heap.PLUGIN)
    found = config.pluginmanager.get_plugin(statement_budget.PLUGIN)
    if found is None:
        found = statement_budget.Plugin()
        config.pluginmanager.register(found, statement_budget.PLUGIN)
    return found
