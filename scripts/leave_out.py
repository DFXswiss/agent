"""A pytest plugin that leaves the tests of another heavy run out of a file two runs share.

    python -m pytest -p scripts.leave_out --leave-out=<file>::<test or class> <file>

pytest collects the whole file, so a test the source does not spell out runs too. What stays out is exactly what pytest
selects where the other run names it: each part of the name is compared with one collected node, as pytest does it, and
never with the text of a node ID, in which a test called `test_a::extra` looks like a child of `test_a`. pytest's own
`--deselect` compares the beginning of that text, so it would also drop a test whose name only begins alike.
"""

from __future__ import annotations

from pathlib import Path

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--leave-out", action="append", default=[], help="a test or class another run starts")


def selects(parts: list[str], item: pytest.Item) -> bool:
    """Whether pytest selects the item by these parts of a name: the nodes below the file, from the outermost on."""
    chain = item.listchain()
    below = next((number for number, node in enumerate(chain, start=1) if isinstance(node, pytest.File)), len(chain))
    nodes = [node.name for node in chain[below:]]
    return len(parts) <= len(nodes) and all(
        name == part or name.split("[")[0] == part for part, name in zip(parts, nodes, strict=False)
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    named = [name.split("::") for name in config.getoption("leave_out")]
    wanted = [(Path(file).resolve(), parts) for file, *parts in named]
    others: list[pytest.Item] = []
    own: list[pytest.Item] = []
    for item in items:
        file = item.path.resolve()
        left_out = any(file == path and selects(parts, item) for path, parts in wanted)
        (others if left_out else own).append(item)
    if others:
        config.hook.pytest_deselected(items=others)
        items[:] = own
