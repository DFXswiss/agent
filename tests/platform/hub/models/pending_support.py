"""The model access decisions left for just after an answer, made in a test as the notification worker makes them
(`agent_hub.models.pending`): the open rows are decided on the test's thread, so a test reads their results right
after the call that left them."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.models import listnames, pending
from agent_hub.scheduler import settings
from agent_hub.sessions.effects import Effects
from tests.platform.hub.models.support import Keys

Write = Callable[[psycopg.Connection[Any], Effects], None]


def drained(keys: Keys) -> list[str]:
    """Decide every open row now, oldest first, as `pending.drain` does; the sessions judged, in that order."""
    found: list[str] = []
    settings.bind(keys.hub.config)  # as the worker binds it
    with keys.hub.pool.connection() as connection:
        with connection.transaction():
            rows = pending.open_rows(connection, None, keys.hub.clock())
        for row in rows:
            found.extend(str(session) for session in pending.decide(keys.hub, connection, row))
    return found


def left(keys: Keys, write: Write, *, lists: bool = False) -> list[str]:
    """`write` the open rows in a transaction of their own, as a route does, and decide them (`drained`); the sessions
    judged. A write that left a row records the signal of the worker once, else none of it. `lists` says that the
    write is one of a further subscription's record (`pending.credential` with a record): it records the signal of
    the stored model lists once after it, whether it left a row or not (ADR-5092); every other write records none."""
    effects = Effects()
    with keys.hub.pool.connection() as connection, connection.transaction():
        before = open_count(keys)
        write(connection, effects)
        written = connection.execute("SELECT count(*) FROM hub.access_pending WHERE decided_at IS NULL").fetchone()
    expected: list[tuple[str, dict[str, UUID | int | str]]] = [(pending.SIGNAL, {})] if written != (before,) else []
    if lists:
        expected.append((listnames.SIGNAL, {}))
    assert effects.signals == expected
    return drained(keys)


def open_count(keys: Keys) -> int:
    """How many rows are open."""
    [(count,)] = keys.rows("SELECT count(*) FROM hub.access_pending WHERE decided_at IS NULL")
    return int(count)
