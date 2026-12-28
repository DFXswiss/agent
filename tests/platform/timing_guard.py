"""Every test marked `timing` is written so that a search of the files finds it. The measurement of the response times,
the only run that uses these tests (ADR-3753), looks for the tests of an endpoint in the files `test_*.py` and takes
those of a file whose text holds the mark first (`scripts/measure_response_time.py` `candidates`). So a test marked
`timing` in another file (`*_test.py`, which pytest collects as well) or by a conftest is missed or ranked behind there,
and nothing would fail. Every collection therefore compares pytest's own marker with the search `timing_files`
(`scripts/affected_tests.py`), which knows the two forms the repository uses (`TIMING_MARK`) and no other, such as
`@mark.timing` after `from pytest import mark`, `pytest.param(..., marks=pytest.mark.timing)` or an alias of the mark: a
test that carries the marker `timing` in a file it does not name stops the run, naming the test (`check`, called from
`tests/platform/conftest.py` before the marker expression deselects anything).

Outside a measuring run of the response times every test marked `timing` is skipped (`skip_time_bounds`): a test of
the software never judges a time bound (docs/a38.md, ADR-3753)."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Sequence
from functools import cache
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "affected_tests.py"
TESTS = "tests/platform"


@cache
def _plan() -> ModuleType:
    """`scripts/affected_tests.py`, which holds the search, loaded once (it is no package)."""
    spec = importlib.util.spec_from_file_location("affected_tests_for_timing_guard", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def lost_timing_tests(items: Sequence[pytest.Item], root: Path) -> list[str]:
    """The node IDs of the collected tests that carry the marker `timing` - however it was set - in a file
    `timing_files` does not name for the repository `root`: its answer for the whole suite (`[TESTS]`), never a question
    about one file (a file target is taken as it is, the whole suite only by the names its search finds, so a
    `*_test.py` that pytest collects would pass a question about itself). A test outside `tests/platform` is lost as
    well."""
    marked: dict[Path, list[str]] = {}
    for item in items:
        if item.get_closest_marker("timing") is not None:
            marked.setdefault(item.path, []).append(item.nodeid)
    if not marked:
        return []
    planned = set(_plan().timing_files(root, [TESTS]))
    lost: list[str] = []
    for path, ids in marked.items():
        try:
            name: str | None = path.resolve().relative_to(root / TESTS).as_posix()
        except ValueError:
            name = None
        if name not in planned:
            lost.extend(ids)
    return sorted(lost)


MEASURING_PLUGIN = "response_times_recorder"
"""The plugin of a measuring run of the response times: `scripts/measure_response_time.py` runs one test with
`-p response_times_recorder` (`scripts/response_times_recorder.py`) to record the hub's own request lines."""
SKIPPED = "a time bound is judged by the measurement of the response times, never by a test run (docs/a38.md, ADR-3753)"
"""The reason a test marked `timing` is skipped outside a measuring run (`skip_time_bounds`)."""


def measuring(config: pytest.Config) -> bool:
    """`config` is a measuring run of the response times (`MEASURING_PLUGIN` is loaded): only there a test marked
    `timing` runs and a hub statement over the budget fails its test (`tests/platform/hub/statement_budget.py`)."""
    return bool(config.pluginmanager.has_plugin(MEASURING_PLUGIN))


def skip_time_bounds(config: pytest.Config, items: Sequence[pytest.Item]) -> None:
    """A test of the software never fails because work took longer than a time bound (docs/a38.md, ADR-3753): every
    test marked `timing` is skipped, in the platform run and in the legacy run, unless the run is a measuring run of
    the response times (`measuring`), which uses these tests as its tool."""
    if measuring(config):
        return
    for item in items:
        if item.get_closest_marker("timing") is not None:
            item.add_marker(pytest.mark.skip(reason=SKIPPED))


def check(config: pytest.Config, items: Sequence[pytest.Item]) -> None:
    """Stop the collection when the search misses a test marked `timing` (`lost_timing_tests`). The repository is
    the directory two above the configuration's root (`tests/platform/pytest.ini`)."""
    lost = lost_timing_tests(items, Path(config.rootpath).resolve().parents[1])
    if lost:
        raise pytest.UsageError(
            "tests marked `timing` that scripts/affected_tests.py timing_files does not find (write the mark as"
            " `@pytest.mark.timing` or as an item of `pytestmark`, in a file `test_*.py`): " + ", ".join(lost)
        )
