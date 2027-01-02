"""What the start of a test hub would repeat in every test with the same result (`start_hub` of the hub's conftest).

The hub process does this work once at its start; a test process starts a hub for thousands of tests. Everything here
ends in the state the hub's own start ends in (`tests/platform/hub/core/test_hub_start.py` compares them), and only
while a test hub starts: the tests of the functions themselves run the functions.

- `once_per_process`: the list of the hub's areas, read from the directory of the package for every extension point, and
  the start offsets of the same jobs.
- `no_hours_left`: the back-fill of the token use per hour, 192 steps with a transaction each, on a database that holds
  no use to sum.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from functools import cache
from typing import Any

import psycopg

from agent_hub import registry
from agent_hub.jobs import runner
from agent_hub.subscriptions import usagehours

read_areas = registry.areas
spread = runner._spread


@cache
def _areas(package: str, _paths: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(read_areas(package))


def areas(package: str = registry.ROOT_PACKAGE) -> list[str]:
    """`registry.areas`, read once per package and path; which attribute an area's module has is read each time."""
    return list(_areas(package, tuple(importlib.import_module(package).__path__)))


_OFFSETS: dict[tuple[tuple[str, float, float], ...], tuple[float, dict[str, float]]] = {}


def offsets(jobs: Sequence[runner.Job]) -> tuple[float, dict[str, float]]:
    """`runner._spread`, computed once for the same names, intervals and delays, the only figures it reads."""
    key = tuple((job.name, job.interval_seconds, job.initial_delay_seconds) for job in jobs)
    if key not in _OFFSETS:
        _OFFSETS[key] = spread(jobs)
    window, found = _OFFSETS[key]
    return window, dict(found)


@contextmanager
def once_per_process() -> Iterator[Callable[[], None]]:
    """Until the yielded function is called, and at the latest until the block ends, the registry and the job runner
    take `areas` and `offsets` from here."""
    before = registry.areas, runner._spread
    waiting = [before]

    def started() -> None:
        if waiting:
            registry.areas, runner._spread = waiting.pop()

    registry.areas, runner._spread = areas, offsets
    try:
        yield started
    finally:
        started()


def no_hours_left(connection: psycopg.Connection[Any], now: datetime) -> bool:
    """The mark the hub's first back-fill leaves (`agent_hub.subscriptions.jobs.fill_usage_hours`), at once, when the
    database has no mark and no use to sum; whether it was written. With any use stored the hub's start sums it."""
    start = usagehours.whole_from(now)
    written = connection.execute(
        "INSERT INTO hub.subscription_usage_hour_fill (id, filled_from, filled_to)"
        " SELECT 1, %(end)s, %(end)s WHERE NOT EXISTS (SELECT 1 FROM hub.subscription_usage)"
        " ON CONFLICT (id) DO NOTHING",
        {"end": start - usagehours.SPAN},
    )
    return written.rowcount == 1
