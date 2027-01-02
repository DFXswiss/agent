"""The prepared statements of a connection over a rollback (ADR-1191).

psycopg prepares a statement at its sixth use on a connection and drops every prepared statement of the connection when
a transaction or a savepoint on it rolls back. The served hub rolls back often: a refused item of a device, a lock that
was not free in time, a read that leaves nothing. So its connections lost their statements before most of them were used
six times, and PostgreSQL planned nearly every statement at every use, which takes longer than running most of them -
also under the audit lock, where every other writer waits.

PostgreSQL itself keeps a prepared statement over a rollback (`PREPARE` is no part of the transaction), and plans it
again by itself after a change of what it reads. `KeptStatements` therefore drops them only when they may no longer fit:

- after a command that drops or alters an object, or that removes the statements, as psycopg does;
- at the next rollback after an error that says that a prepared statement itself does not fit (`BROKEN`), for example
  when a migration changed the type of a column it answers: the next use prepares it anew. Without this the statement
  would fail on the connection until it is closed.

What psycopg does at every other error stays: a statement whose first prepared use failed is closed again.

This replaces a private object of psycopg, so the extra `hub` pins its version exactly: before 3.3.11 psycopg did not
call `validate` for a statement already prepared, and recorded one as prepared that an aborted pipeline never sent."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

import psycopg
from psycopg import pq
from psycopg._preparing import Prepare, PrepareManager

BROKEN = frozenset({b"0A000", b"26000", b"42P05"})
"""The SQLSTATEs of a prepared statement that does not fit: its answer changed its type (`feature_not_supported`), the
server does not know it, or the server has another one of its name."""
_CHANGES = re.compile(rb"^(?:DROP|ALTER|DISCARD ALL|DEALLOCATE ALL)\b")


class KeptStatements(PrepareManager):
    """psycopg's record of the prepared statements of one connection, kept over a rollback (module docstring)."""

    def __init__(self) -> None:
        super().__init__()
        self.stale = False

    def validate(self, key: Any, prep: Prepare, name: bytes, results: Sequence[pq.abc.PGresult]) -> None:
        """psycopg calls it with the results of every statement."""
        for result in results:
            if result.status == pq.ExecStatus.FATAL_ERROR:
                self.stale |= result.error_field(pq.DiagnosticField.SQLSTATE) in BROKEN
            elif _CHANGES.match(result.command_status or b""):
                self.stale = True
        super().validate(key, prep, name, results)

    def clear(self) -> bool:
        """psycopg calls it at every rollback and after a command that changes objects. Once the record may not fit, the
        server drops its statements also when the record names none: it may hold some of the next names (`42P05`)."""
        if not self.stale:
            return False
        self.stale = False
        super().clear()
        self._to_flush.clear()
        self._to_flush.append(None)
        return True


def keep_statements(connection: psycopg.Connection[Any]) -> None:
    """Give a new connection, which has prepared nothing yet, a `KeptStatements`. One that has it already, because it is
    set up once more, keeps it and drops its statements with its next command: a new record would count their names from
    the start again, while the server still has them."""
    if isinstance(connection._prepared, KeptStatements):
        connection._prepared.stale = True
        connection._prepared.clear()
        return
    kept = KeptStatements()
    kept.prepare_threshold = connection.prepare_threshold
    if connection.prepared_max is not None:
        kept.prepared_max = connection.prepared_max
    connection._prepared = kept
