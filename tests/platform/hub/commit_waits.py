"""Which commits on a pool of the hub wait for the disk, told by the server's own condition instead of a duration.

PostgreSQL holds back the answer of a `COMMIT` until the write-ahead log is on the disk when the transaction wrote
something and its `synchronous_commit` is not `off`. How long that takes is the disk's matter and no test asserts it
(ADR-3753); whether it happens is decided before the `COMMIT` is sent. `watched_pool` therefore asks the server right
before each `COMMIT` of its one connection for both facts, within the transaction that is about to end:
`pg_current_xact_id_if_assigned()`, which is null in a transaction that wrote nothing, and the setting itself, which the
transaction may have changed for itself alone (`set_config` with `is_local`). It never calls a commit free of the wait
that is not; a transaction with an ID that wrote nothing counts as waiting although the server lets it go.

The question goes through psycopg's hook for the commands of the connection, like the hub's own timing
(`agent_hub.http.timing.TimedConnection`), below that timing: it adds no statement to the hub's figures. A statement
that commits itself (autocommit) has no moment before its commit, so it is noted by its owner alone (`alone`).

Nothing here slows the server or reads a counter of it, so a test that uses this runs beside others."""

from __future__ import annotations

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from unittest import mock

import psycopg
from psycopg import pq
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.db import pool as pool_module
from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase

Pool = ConnectionPool[psycopg.Connection[Any]]
WAITS = (
    "SELECT pg_catalog.pg_current_xact_id_if_assigned() IS NOT NULL"
    " AND pg_catalog.current_setting('synchronous_commit') <> 'off'"
)
"""Whether the commit of the running transaction waits for the disk."""


@dataclass
class Commits:
    """What the watched connections committed, each with the owner of the statement (`timing.CURRENT`)."""

    seen: list[tuple[str, bool]] = field(default_factory=list)
    """The owner of each `COMMIT`, and whether it waited for the disk."""
    alone: list[str] = field(default_factory=list)
    """The owner of each statement that committed itself; not those of the pool (its session settings)."""

    def waited(self, owner: str) -> list[bool]:
        """Whether each commit of `job <owner>` waited for the disk, in their order."""
        name = f"job {owner}"
        assert name not in self.alone, "a statement committed itself, so nothing tells whether it waited"
        return [waited for found, waited in self.seen if found == name]

    def none_waited(self, owner: str) -> int:
        """Every commit of `job <owner>` went without a wait for the disk; how many there were, which are all the hub's
        own figures hold."""
        name, waits = f"job {owner}", self.waited(owner)
        assert not any(waits), f"{waits.count(True)} of {len(waits)} commits waited for the disk"
        figures = [item for item in timing.TIMINGS.snapshot().statements if item.owner == name]
        assert sum(item.count for item in figures if item.shape.text == "COMMIT") == len(waits), figures
        return len(waits)


def owner_now() -> str:
    owner = timing.CURRENT.get()
    return owner.name if owner is not None else timing.UNATTRIBUTED


@contextmanager
def watched_pool(database: HubDatabase) -> Iterator[tuple[Pool, Commits]]:
    """A pool of one connection of the hub's writer, as the hub opens it, and its commits. Before it is handed out a
    transaction that writes and leaves the setting alone is seen to wait, one that only reads is not, and a statement in
    autocommit is seen: a hook that no longer runs, or a server that never waits, fails here."""
    commits = Commits()

    class Watched(timing.TimedConnection):
        def _exec_command(self, command: Any, *args: Any, **kwargs: Any) -> Generator[Any, Any, Any]:
            send = super()._exec_command
            if command != b"COMMIT" or self.pgconn.transaction_status != pq.TransactionStatus.INTRANS:
                return send(command, *args, **kwargs)
            return self._asked(send(command, *args, **kwargs))

        def _asked(self, commit: Generator[Any, Any, Any]) -> Generator[Any, Any, Any]:
            answer = yield from psycopg.Connection._exec_command(self, WAITS)
            assert answer is not None, "the commits of a pipeline are not watched"
            commits.seen.append((owner_now(), answer.get_value(0, 0) == b"t"))
            return (yield from commit)

        def _start_query(self) -> Generator[Any, Any, None]:
            idle = self.pgconn.transaction_status == pq.TransactionStatus.IDLE
            if self.autocommit and idle and owner_now() != f"thread {pool_module.POOL_OWNER}":
                commits.alone.append(owner_now())
            return super()._start_query()

    with mock.patch.object(pool_module, "TimedConnection", Watched):
        pool = pool_module.open_pool(parse_connection_string(database.writer_url), min_size=1, max_size=1)
        try:
            with timing.attributed("control"):
                with pool_module.transaction(pool) as connection:
                    connection.execute("SELECT pg_catalog.pg_logical_emit_message(true, 'test', 'a record to flush')")
                with pool_module.transaction(pool) as connection:
                    connection.execute("SELECT 1")
                with pool_module.single(pool) as connection:
                    connection.execute("SELECT 1")
            assert commits == Commits([("job control", True), ("job control", False)], ["job control"])
            commits.seen.clear()
            commits.alone.clear()
            yield pool, commits
        finally:
            pool.close()
