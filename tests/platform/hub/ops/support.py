"""Test support of the operations page: invented items, one pass of a writer, and what the hub stored and sent."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

from agent_hub.ops import store
from agent_hub.ops.store import Item, Written
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import HubHarness

PROBE = "probe"
"""The kind of the invented writer of these tests."""


def item(key: str, colour: str, now: datetime, *, seconds: float = 60, **fields: Any) -> Item:
    """An item of the kind `probe`, measured at `now` and valid for `seconds`."""
    values: dict[str, Any] = {"kind": PROBE, "ref": key, "name": f"device-{key}", "state": "ok", **fields}
    return Item(key=key, colour=colour, measured_at=now, stale_at=now + timedelta(seconds=seconds), **values)


def write(hub: HubHarness, items: Collection[Item], *, owns: Collection[str] = (PROBE,)) -> Written:
    """One pass of a writer at the hub's clock: the transaction, and the frame after its commit."""
    with hub.pool.connection() as connection, connection.transaction():
        written = store.write(connection, list(items), hub.clock(), owns=owns)
    store.announce(written)
    return written


def read(hub: HubHarness, order: str = "state", limit: int = 500, search: store.Search | None = None) -> dict[str, Any]:
    """The answer of the route, or of its search, at the hub's clock."""
    with hub.pool.connection() as connection:
        return store.read(connection, hub.clock(), order=order, limit=limit, search=search)


@contextmanager
def writers_held(hub: HubHarness) -> Iterator[Callable[[int], None]]:
    """Hold the lock of the writers for the block; the function it gives returns once so many writers wait for it."""
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(store.LOCK_SQL, (store.WRITE_LOCK,))

        def until(waiting: int) -> None:
            deadline = time.monotonic() + 20
            while True:
                [(found,)] = connection.execute(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND objid = %s"
                    " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())",
                    (store.WRITE_LOCK,),
                ).fetchall()
                if found == waiting:
                    return
                assert time.monotonic() < deadline, "the writers never waited for the lock"
                time.sleep(0.005)

        yield until


def colours(hub: HubHarness) -> dict[str, str]:
    return {found["key"]: found["colour"] for found in read(hub)["items"]}


def stored(hub: HubHarness) -> dict[str, tuple[str, datetime]]:
    """The colour and the time of the last change of every stored item but the summary."""
    with hub.pool.connection() as connection:
        rows = connection.execute(
            "SELECT key, colour, changed_at FROM hub.ops_item WHERE key <> %s", (store.SUMMARY,)
        ).fetchall()
    return {row[0]: (row[1], row[2]) for row in rows}


def person(hub: HubHarness, role: str = "operator", revoked: int | None = None) -> uuid.UUID:
    """A person with a platform role (revoked at the log position `revoked`)."""
    user = uuid.uuid4()
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.platform_role (user_id, role, granted_seq, revoked_seq) VALUES (%s, %s, 1, %s)",
            (user, role, revoked),
        )
    return user


def told(published: MemoryPublisher) -> list[uuid.UUID]:
    """Whom the frame of the page reached since the last call, each time it was sent; the frame has no content."""
    found = [sent for sent in published.items() if sent.frame == store.FRAME]
    published.clear()
    assert all((sent.audience.kind, sent.data) == ("user", {}) for sent in found)
    return [sent.audience.id for sent in found]
