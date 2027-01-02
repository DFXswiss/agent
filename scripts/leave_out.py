"""A pytest plugin that leaves the tests of another heavy run out of a file two runs share.

    python -m pytest -p scripts.leave_out --leave-out=<file>::<test or class> <file>

pytest collects the whole file, so a test the source does not spell out runs too: only what an option names stays out,
with its cases, and every other test runs. pytest's own `--deselect` compares the beginning of a name relative to its
root directory, so it would also drop a test whose name only begins like the one it names, without a word.
"""

from __future__ import annotations

from pathlib import Path

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--leave-out", action="append", default=[], help="a test or class another run starts")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    named = [name.partition("::") for name in config.getoption("leave_out")]
    names = {(Path(file).resolve(), test) for file, _colons, test in named}

    def left_out(item: pytest.Item) -> bool:
        # the name without its cases: a case may hold any text, also `::`
        parts = item.nodeid.partition("::")[2].partition("[")[0].split("::")
        file = item.path.resolve()
        return any((file, "::".join(parts[:count])) in names for count in range(1, len(parts) + 1))

    others = [item for item in items if left_out(item)]
    if others:
        config.hook.pytest_deselected(items=others)
        items[:] = [item for item in items if not left_out(item)]
