"""Reads kept for one snapshot or one registration (ADR-1191, V1 and V33 of the hub call inventory).

`GET /v1/device/state` asks some thirty areas in one repeatable-read transaction. Several of them need the same rows -
the head of the platform log, the central executors, the users the device is eligible for, the device's live sessions -
and each read them again. Inside `snapshot(connection)` the read of such rows runs once (`once`) and its result serves
every later reader; outside such a block `once` always reads, so no other route is touched.

A result may be kept only for rows the transaction itself does not write: a repeatable-read transaction sees no other
transaction's change, so a second read would give the same rows. A reader must not change what `once` returned.

The registration of a `subagent.request` (`agent_hub.operations.register`) is no repeatable-read transaction, and it
asked for the same rows again as well: the task's pin and model, the profiles, the scheduler's candidates of a reviewer
that falls back. It keeps them apart (`registration`, `once_registered`), because a reader of `once` may read rows the
registration writes (the head of the platform log). There a result may be kept only for rows the registration does not
write and that it need not read again after a lock: the first read decides the whole registration, so two of its checks
never decide on two states of a row. What a placement must see as it is under the placement lock - occupancy,
reservations, bookings (`agent_hub.scheduler.load.refreshed`, `agent_hub.operations.placement.with_room`) - is never
kept.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from typing import Any, cast

_Kept = ContextVar[tuple[object, dict[Hashable, Any]] | None]
_KEPT: _Kept = ContextVar("agent_hub_db_kept", default=None)
_REGISTERED: _Kept = ContextVar("agent_hub_db_registered", default=None)


@contextmanager
def _block(kept: _Kept, connection: object) -> Iterator[None]:
    token = kept.set((connection, {}))
    try:
        yield
    finally:
        kept.reset(token)


def snapshot(connection: object) -> AbstractContextManager[None]:
    """Keep the reads of `once` on `connection` until the block ends; only around a repeatable-read transaction."""
    return _block(_KEPT, connection)


def registration(connection: object) -> AbstractContextManager[None]:
    """Keep the reads of `once_registered` on `connection` until the block ends: around the registration of one
    `subagent.request` (module docstring)."""
    return _block(_REGISTERED, connection)


def once[T](connection: object, key: Hashable, read: Callable[[], T]) -> T:
    """`read()`, run once per `key` inside the `snapshot` of this connection and every time outside of one. A read that
    fails keeps nothing."""
    return _once(_KEPT, connection, key, read)


def once_registered[T](connection: object, key: Hashable, read: Callable[[], T]) -> T:
    """`once` for the `registration` of this connection: `read()` once per `key` inside it, every time outside."""
    return _once(_REGISTERED, connection, key, read)


def _once[T](kept: _Kept, connection: object, key: Hashable, read: Callable[[], T]) -> T:
    found = kept.get()
    if found is None or found[0] is not connection:
        return read()
    values = found[1]
    if key not in values:
        values[key] = read()
    return cast(T, values[key])
