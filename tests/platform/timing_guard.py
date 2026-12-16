"""No test marked `timing` runs in no job (`platform-runner.yml`): the shards leave out every test marked `timing`
(`-m "... and not timing"`), and the job `timing` collects only the files `plan` names (`scripts/affected_tests.py`
`timing_files`, which finds them by the text of the mark, `TIMING_MARK`). A test whose mark that text misses -
`@mark.timing` after `from pytest import mark`, `pytest.param(..., marks=pytest.mark.timing)`, an alias of the mark, a
mark a conftest adds - would run nowhere and nothing would fail. So every collection compares pytest's own marker with
the plan: a test that carries the marker `timing` in a file `timing_files` does not name stops the run, naming the test
(`check`, called from `tests/platform/conftest.py` before the marker expression deselects anything)."""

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
    """`scripts/affected_tests.py`, the plan of the CI jobs, loaded once (it is no package)."""
    spec = importlib.util.spec_from_file_location("affected_tests_for_timing_guard", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def lost_timing_tests(items: Sequence[pytest.Item], root: Path) -> list[str]:
    """The node IDs of the collected tests that carry the marker `timing` - however it was set - in a file the plan
    of the job `timing` does not name for the repository `root`: the plan's own answer for the whole suite,
    `timing_files(root, [TESTS])` as `plan` calls it for a manual run, never a question about one file (a file target is
    taken as it is, the whole suite only by the names its search finds, so a `*_test.py` that pytest collects would
    pass a question about itself and still run in no part). A test outside `tests/platform` is lost as well."""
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


def check(config: pytest.Config, items: Sequence[pytest.Item]) -> None:
    """Stop the collection when a test marked `timing` would run in no job (`lost_timing_tests`). The repository is
    the directory two above the configuration's root (`tests/platform/pytest.ini`)."""
    lost = lost_timing_tests(items, Path(config.rootpath).resolve().parents[1])
    if lost:
        raise pytest.UsageError(
            "tests marked `timing` that the job `timing` would not run (scripts/affected_tests.py timing_files does not"
            " find their mark: write it as `@pytest.mark.timing` or as an item of `pytestmark`): " + ", ".join(lost)
        )
