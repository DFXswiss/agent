"""Which work of this process holds which connection to the database now (#4724).

PostgreSQL names the session that holds a lock by its process ID and tells nothing about the work behind it. The pool
notes every lending (`agent_hub.db.pool.HubPool.getconn`) and drops it at the return, so `agent_hub.db.lockwatch` can
name the request, job or worker behind a process ID and where its thread is. One entry of a dictionary per lending,
written and read as one operation; nothing of a request's content is kept. The connection carries the process ID it was
noted under (`BACKEND`), since one that was closed while it was lent no longer names it at the return.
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
BACKEND = "agent_hub_backend"
"""The attribute of a lent connection with the process ID its entry has (`lent`); None once it is returned."""


def lent(connection: psycopg.Connection[Any]) -> None:
    """The calling thread borrowed `connection`."""
    owner = CURRENT.get()
    name = UNATTRIBUTED if owner is None else owner.name
    pid = connection.pgconn.backend_pid
    setattr(connection, BACKEND, pid)
    _LENT[pid] = Holder(name, threading.get_ident())


def returned(connection: psycopg.Connection[Any]) -> None:
    """`connection` goes back to its pool: its entry is dropped by the process ID noted at the lending, without asking
    the connection, so also for one that broke or was closed meanwhile (`agent_hub.db.advisory.unlock`). Nothing
    happens for one whose lending was not noted (`agent_hub.db.pool.HubPool.lane`). It never raises: the pool must get
    every connection back, or it has one place less for good."""
    pid = getattr(connection, BACKEND, None)
    if pid is not None:
        setattr(connection, BACKEND, None)
        _LENT.pop(pid, None)


def holding(pid: int) -> Holder | None:
    """The work that holds the connection of the server process `pid`, None when this process lent none."""
    return _LENT.get(pid)
