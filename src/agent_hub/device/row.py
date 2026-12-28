"""The requesting device's own row, read once for `GET /v1/device/state` (V1 of the hub call inventory, ADR-1191).

The sections of the device state asked the device's row of `hub.device` again and again - its kind, its announced
features, whether its runner meets the minimum version, its class and capacity, its certification - about twelve
probes of the primary key per request (#2290). `agent_hub.device.state.active_state` reads the row once (`read`) and
keeps it for the rest of the request (`kept`); the readers of these columns (`features.announced`,
`features.features_of`, `runner_version.device_below` and the sections' own reads) take a kept row of the same device
(`kept_for`) and read the table themselves otherwise, as before.

The device state is one repeatable-read transaction that writes no row of `hub.device` (`agent_hub.device.routes`), so
every read of the row in it gives what `read` gave: keeping it changes no answer. Outside a `kept` block nothing is
kept, so no other route is touched.

The registration of a `subagent.request` (`agent_hub.operations.register`, V33) keeps the row of the parent's device as
well: it writes no row of `hub.device` either, and opens the block before it can read the row (`keep`). Its one read
then decides every check of that device, as `features.features_and_version` did for some of them before.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db.kept import Read, rows

Connection = psycopg.Connection[Any]

READ = (
    "SELECT d.id, d.kind, d.features, d.runner_version, d.vm_class, d.capacity, d.certified_seq, d.state"
    " FROM hub.device d WHERE d.id = %s"
)
"""The statement of `read`: one probe of `device_pkey`."""


@dataclass(frozen=True)
class DeviceRow:
    """The columns of a device's row the device state reads."""

    id: UUID
    kind: str
    features: frozenset[str]
    runner_version: int | None
    vm_class: str | None
    capacity: Any
    certified_seq: int | None
    state: str


_KEPT: ContextVar[DeviceRow | None] = ContextVar("agent_hub_device_row", default=None)


def row_read(device_id: UUID) -> Read:
    """The read of `read`."""
    return Read(READ, (device_id,))


def read(connection: Connection, device_id: UUID) -> DeviceRow | None:
    """The device's row, None without one."""
    return _row(next(iter(rows(connection, row_read(device_id))), None))


def _row(row: Any) -> DeviceRow | None:
    if row is None:
        return None
    found, kind, features, version, vm_class, capacity, certified, state = row
    return DeviceRow(
        id=UUID(str(found)),
        kind=str(kind),
        features=frozenset(str(token) for token in features or ()),
        runner_version=None if version is None else int(version),
        vm_class=None if vm_class is None else str(vm_class),
        capacity=capacity,
        certified_seq=None if certified is None else int(certified),
        state=str(state),
    )


@contextmanager
def kept(row: DeviceRow | None) -> Iterator[None]:
    """Keep `row` for the readers of this context until the block ends (module docstring)."""
    token = _KEPT.set(row)
    try:
        yield
    finally:
        _KEPT.reset(token)


def keep(row: DeviceRow | None) -> None:
    """Keep `row` from here on, inside a `kept` block opened before the row could be read; the block's end drops it."""
    _KEPT.set(row)


def kept_for(device_id: object) -> DeviceRow | None:
    """The kept row when it is the row of `device_id`, else None (the caller reads the table)."""
    found = _KEPT.get()
    if found is None or str(found.id) != str(device_id):
        return None
    return found


def of(connection: Connection, device_id: UUID) -> DeviceRow | None:
    """The row of `device_id`: the kept one, else `read` (a section of the device state called on its own)."""
    found = kept_for(device_id)
    return found if found is not None else read(connection, device_id)


def sent(connection: Connection, device_id: UUID) -> Callable[[], DeviceRow | None]:
    """`read` with its answer read by the returned call, for a statement that goes out in a pipeline."""
    asked = connection.execute(READ, (device_id,))
    return lambda: _row(asked.fetchone())
