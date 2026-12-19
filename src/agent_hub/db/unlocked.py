"""The unlocked read of a write path: whether a request changes anything, decided without a row lock (ADR-1191
section 4).

A write route locks its rows before it decides whether anything changes. When it changes nothing, the locks alone made
it a write transaction - row locks are records of the write-ahead log with a transaction ID - whose `COMMIT` waited
for the log's flush; on GitHub's runners a stall of that flush put one repeated report of `POST /v1/device/pr-outcomes`
at 417.4 ms (platform-runner run 50440132617, inventory entry V9). The merge requests, grants and orders answer such a
repetition from an unlocked read (#1729, #1741); this module does the same for a route whose decision runs through
much shared code, by running that code once in a read:

- The caller opens the read's transaction with `begin_read` (`REPEATABLE READ READ ONLY`): every statement of it
  sees one snapshot, and PostgreSQL refuses every write in it before the write touches a row.
- Inside `unlocked()` the locking reads of the path read the same rows without their lock
  (`agent_hub.sessions.taskstate.lock_tasks`, `agent_hub.attention.store`), and the writers call `changes()` before
  their first write: it raises `WouldChange` there.
- A read that ends without one changed nothing; its answer is the answer of the request, taken at the snapshot, and
  its transaction held no row lock, wrote nothing and got no transaction ID. Its commit writes nothing to the log.
- A read that ends with `WouldChange`, or with a write PostgreSQL refused (`would_change`), is rolled back: the caller
  runs the request as before - every lock in its order, every write, its durable commit -, and that run decides again
  under the locks, so a row another request changed after the read is seen there.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import psycopg
from psycopg import errors

_ACTIVE: ContextVar[bool] = ContextVar("agent_hub_unlocked_read", default=False)


@contextmanager
def begin_read(connection: psycopg.Connection[Any]) -> Iterator[None]:
    """The transaction of an unlocked read on `connection` (module docstring): it begins with
    `BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY`, one statement, and is rolled back when the block raises; the
    connection's settings are as before afterwards, so a transaction after it on the same connection runs as every
    other."""
    before = (connection.read_only, connection.isolation_level)
    connection.read_only, connection.isolation_level = True, psycopg.IsolationLevel.REPEATABLE_READ
    try:
        with connection.transaction():
            yield
    finally:
        connection.read_only, connection.isolation_level = before


class WouldChange(Exception):
    """The unlocked read found something to change (module docstring)."""


@contextmanager
def unlocked() -> Iterator[None]:
    """Run the block as an unlocked read (module docstring)."""
    token = _ACTIVE.set(True)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def active() -> bool:
    """The code runs inside `unlocked()`: a locking read reads without its lock."""
    return _ACTIVE.get()


def changes() -> None:
    """A writer is about to write: inside `unlocked()` the read ends here with `WouldChange`, else nothing."""
    if _ACTIVE.get():
        raise WouldChange


def would_change(error: BaseException) -> bool:
    """`error` ended an unlocked read because the request changes something: `WouldChange`, a write PostgreSQL refused
    in the read-only transaction, or a statement of the pipeline aborted after such a write."""
    found: BaseException | None = error
    while found is not None:
        if isinstance(found, WouldChange | errors.ReadOnlySqlTransaction | psycopg.errors.PipelineAborted):
            return True
        found = found.__cause__ or found.__context__
    return False
