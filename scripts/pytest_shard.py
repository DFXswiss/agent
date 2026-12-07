"""One shard of a pytest suite per CI job (ADR-552): GitHub Actions runs the suites of this public repository, every
job under 10 minutes, so a suite runs as a matrix of shards.

Load it with `-p pytest_shard` (`scripts/` on `PYTHONPATH`) and set `PYTEST_SHARD=<index>/<count>` (1-based): the run
keeps the tests of every test file whose stable hash (CRC-32 of its path) falls on that shard, so the shards of one
matrix are disjoint and together the whole suite, on every runner and every xdist worker alike. The other tests are
reported as deselected. Without the variable every test runs; an invalid value stops the run.
"""

from __future__ import annotations

import os
import re
import zlib
from typing import Any

VARIABLE = "PYTEST_SHARD"
_SPEC_RE = re.compile(r"^([1-9][0-9]{0,2})/([1-9][0-9]{0,2})$")


class ShardError(ValueError):
    """`PYTEST_SHARD` is not `<index>/<count>` with 1 <= index <= count <= 999."""


def parse(value: str) -> tuple[int, int]:
    """`(index, count)` of `<index>/<count>`."""
    found = _SPEC_RE.fullmatch(value.strip())
    if found is None:
        raise ShardError(f"{VARIABLE} must be <index>/<count>, not {value!r}")
    index, count = int(found.group(1)), int(found.group(2))
    if index > count:
        raise ShardError(f"{VARIABLE} index {index} is above the count {count}")
    return index, count


def shard_of(path: str, count: int) -> int:
    """The 1-based shard of the test file `path` among `count` shards."""
    return zlib.crc32(path.encode()) % count + 1


def pytest_collection_modifyitems(config: Any, items: list[Any]) -> None:
    value = os.environ.get(VARIABLE, "")
    if not value:
        return
    index, count = parse(value)
    kept: list[Any] = []
    dropped: list[Any] = []
    for item in items:
        path = item.nodeid.split("::", 1)[0]
        (kept if shard_of(path, count) == index else dropped).append(item)
    items[:] = kept
    if dropped:
        config.hook.pytest_deselected(items=dropped)
