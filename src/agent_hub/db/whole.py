"""Results received whole: a statement whose answer waits for the process's interpreter once, not once per part
(ADR-1191).

psycopg reads the answer of a statement in parts: the server sends about 8 KiB at a time, and for every part that
arrives psycopg takes the interpreter lock again, looks whether the answer is complete and waits on. While another
thread of the hub computes, each time costs up to the interpreter's switch interval (5 ms) per such thread, so the
time of a statement grows with the size of its answer and not with its work: with one busy thread beside it, the
assignment of `GET /v1/device/pr-watch` (500 rows, about 320 KB) took more than 100 ms in 40 of 40 executions (at most
174 ms) where it took at most 18 ms alone, and the same work answered in one narrow row at most 31 ms (#2703).

`WholeCursor` runs a statement in one call of libpq (`PQexecParams`), which psycopg makes without the interpreter lock:
the statement is sent, worked on and received to its last byte while the other threads run, and the lock is taken once,
when the answer is complete. The rows, their types and the errors are psycopg's own, and the hub's timer
(`agent_hub.http.timing.TimedCursor.execute`) measures the statement from the same begin to the same end.

It is for a read with a wide answer. It takes one statement per call, never prepares it (`PQprepare` keeps the
interpreter lock while the server plans) and works outside a pipeline.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg import pq
from psycopg.abc import Params, PQGen, Query

from agent_hub.http.timing import TimedCursor


class WholeCursor(TimedCursor):
    """A timed cursor whose `execute` receives the answer in one call (module docstring). `_execute_gen` is psycopg's
    private generator of `execute`; `test_whole.test_a_statement_of_the_cursor_is_one_call_of_libpq` fails when
    `execute` no longer runs it."""

    def _execute_gen(
        self, query: Query, params: Params | None = None, *, prepare: bool | None = None, binary: bool | None = None
    ) -> PQGen[None]:
        """psycopg's own steps - the `BEGIN` of a connection outside autocommit, the parameters, the check and the
        rows of the result - around the one call; `prepare` changes nothing."""
        yield from self._start_query(query)
        asked = self._convert_query(query, params)
        self._query = asked
        result = self._pgconn.exec_params(
            asked.query,
            asked.params,
            param_types=asked.types,
            param_formats=asked.formats,
            result_format=pq.Format.BINARY if binary else self.format,
        )
        self._check_results([result])
        self._set_results([result])
        self._last_query = query


@contextmanager
def whole_results(connection: psycopg.Connection[Any]) -> Iterator[None]:
    """Every statement of `connection.execute` inside the block runs on a `WholeCursor`; afterwards the connection's
    cursors are the ones of before."""
    before = connection.cursor_factory
    connection.cursor_factory = WholeCursor
    try:
        yield
    finally:
        connection.cursor_factory = before
