"""Reads kept for one snapshot (ADR-1191, V1 of the hub call inventory).

`GET /v1/device/state` asks some thirty areas in one repeatable-read transaction. Several of them need the same rows -
the head of the platform log, the central executors, the users the device is eligible for, the device's live sessions -
and each read them again. Inside `snapshot(connection)` the read of such rows runs once (`once`) and its result serves
every later reader; outside such a block `once` always reads, so no other route is touched.

A result may be kept only for rows the transaction itself does not write: a repeatable-read transaction sees no other
transaction's change, so a second read would give the same rows. A reader must not change what `once` returned.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, cast

_KEPT: ContextVar[tuple[object, dict[Hashable, Any]] | None] = ContextVar("agent_hub_db_kept", default=None)


@contextmanager
def snapshot(connection: object) -> Iterator[None]:
    """Keep the reads of `once` on `connection` until the block ends; only around a repeatable-read transaction."""
    token = _KEPT.set((connection, {}))
    try:
        yield
    finally:
        _KEPT.reset(token)


def once[T](connection: object, key: Hashable, read: Callable[[], T]) -> T:
    """`read()`, run once per `key` inside the `snapshot` of this connection and every time outside of one. A read that
    fails keeps nothing."""
    found = _KEPT.get()
    if found is None or found[0] is not connection:
        return read()
    values = found[1]
    if key not in values:
        values[key] = read()
    return cast(T, values[key])
