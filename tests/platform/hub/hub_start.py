"""What the start of a test hub would repeat in every test with the same result (`start_hub` of the hub's conftest).

The hub process does this work once at its start; a test process starts a hub for thousands of tests. Everything here
ends in the state the hub's own start ends in (`tests/platform/hub/core/test_hub_start.py` compares them), and only
while a test hub starts: the tests of the functions themselves run the functions.

- `once_per_process`: the list of the hub's areas, read from the directory of the package for every extension point, and
  the start offsets of the same jobs. The registry and the job runner call `areas` and `offsets` of this module from its
  import on; both remember only for the start that asked for it, in its own context, and are the hub's own functions
  for every other caller. So nothing is put back after a start, and starts beside each other cannot disturb one another.
- `no_hours_left`: the back-fill of the token use per hour, 192 steps with a transaction each, on a database that holds
  no use to sum; only for a hub with the registered jobs, which include the back-fill.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any

import psycopg

from agent_hub import registry
from agent_hub.jobs import runner
from agent_hub.subscriptions import usagehours

read_areas = registry.areas
spread = runner._spread

_AREAS: dict[tuple[str, tuple[str, ...]], tuple[str, ...]] = {}
_OFFSETS: dict[tuple[tuple[str, float, float], ...], tuple[float, dict[str, float]]] = {}


class _Start:
    """One start of a test hub."""

    def __init__(self) -> None:
        self.running = True


_START: ContextVar[_Start | None] = ContextVar("test_hub_start", default=None)
"""The start this code belongs to. The app's lifespan runs in a copy of the context of the start, for the whole life of
the hub: so the start itself says when it has ended, not the variable."""


def _starting() -> bool:
    start = _START.get()
    return start is not None and start.running


def areas(package: str = registry.ROOT_PACKAGE) -> list[str]:
    """`registry.areas`; in a start, read once per package and path. Which attribute an area's module has is read each
    time."""
    if not _starting():
        return read_areas(package)
    key = (package, tuple(importlib.import_module(package).__path__))
    if key not in _AREAS:
        _AREAS[key] = tuple(read_areas(package))
    return list(_AREAS[key])


def offsets(jobs: Sequence[runner.Job]) -> tuple[float, dict[str, float]]:
    """`runner._spread`; in a start, computed once for the same names, intervals and delays, the only figures it
    reads."""
    if not _starting():
        return spread(jobs)
    key = tuple((job.name, job.interval_seconds, job.initial_delay_seconds) for job in jobs)
    if key not in _OFFSETS:
        _OFFSETS[key] = spread(jobs)
    window, found = _OFFSETS[key]
    return window, dict(found)


registry.areas, runner._spread = areas, offsets


@contextmanager
def once_per_process() -> Iterator[Callable[[], None]]:
    """Until the yielded function is called, and at the latest until the block ends, `areas` and `offsets` remember for
    the code of this block and for what it starts."""
    start = _Start()

    def started() -> None:
        start.running = False

    _START.set(start)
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
