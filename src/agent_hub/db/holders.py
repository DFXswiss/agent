"""Which work of this process holds which connection to the database now (#4724).

PostgreSQL names the session that holds a lock by its process ID and tells nothing about the work behind it. The pool
notes every lending (`agent_hub.db.pool.HubPool.getconn`) and drops it at the return, so `agent_hub.db.lockwatch` can
name the request, job or worker behind a process ID and where its thread is. One entry of a dictionary per lending,
written and read as one operation; nothing of a request's content is kept.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

import psycopg

from agent_hub.http.timing import CURRENT, UNATTRIBUTED


@dataclass(frozen=True)
class Holder:
    """The work a connection is lent to."""

    name: str
    """The owner of its statements (`agent_hub.http.timing.Owner.name`): a route's template, a job or a worker."""
    thread: int


_LENT: dict[int, Holder] = {}


def lent(connection: psycopg.Connection[Any]) -> None:
    """The calling thread borrowed `connection`."""
    owner = CURRENT.get()
    name = UNATTRIBUTED if owner is None else owner.name
    _LENT[connection.pgconn.backend_pid] = Holder(name, threading.get_ident())


def returned(connection: psycopg.Connection[Any]) -> None:
    """`connection` goes back to its pool. One that broke no longer names its process: its entry stays until a later
    connection has that process ID."""
    _LENT.pop(connection.pgconn.backend_pid, None)


def holding(pid: int) -> Holder | None:
    """The work that holds the connection of the server process `pid`, None when this process lent none."""
    return _LENT.get(pid)
