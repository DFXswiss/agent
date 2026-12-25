"""Results received whole (`agent_hub.db.whole`, ADR-1191): one call of libpq per statement, with psycopg's rows, errors
and transactions, on the hub's timer."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.db.whole import WholeCursor, whole_results
from agent_hub.http import timing

WIDE = "SELECT n, repeat('A', 379) FROM generate_series(1, %s) n"
"""An answer of many of the parts a server sends at a time (about 8 KiB each) at 500 rows."""
TYPED = (
    "SELECT %(id)s::uuid, %(at)s::timestamptz, %(names)s::text[], %(number)s::int, NULL::text, true,"
    " '{\"a\": [1]}'::jsonb, %(text)s"
)
VALUES = {
    "id": UUID("0190f0f0-0000-7000-8000-000000000001"),
    "at": datetime(2026, 12, 24, 19, 5, tzinfo=UTC),
    "names": ["a", "b"],
    "number": 7,
    "text": "é",
}


class Calls:
    """libpq's connection as the cursor sees it, with the names of the methods that were called."""

    def __init__(self, pgconn: Any) -> None:
        self._pgconn = pgconn
        self.names: list[str] = []

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._pgconn, name)
        if callable(found):
            self.names.append(name)
        return found


@pytest.fixture
def figures(monkeypatch: pytest.MonkeyPatch) -> timing.Timings:
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    return found


def test_a_statement_of_the_cursor_is_one_call_of_libpq(hub_pool: ConnectionPool[Any]) -> None:
    """psycopg's own cursor sends the statement and then reads its answer part by part; this one asks libpq once,
    also for an answer of many parts. Red when psycopg no longer runs `_execute_gen` for `execute`."""
    with hub_pool.connection() as connection:
        connection.autocommit = True
        try:
            with whole_results(connection):
                cursor = connection.cursor()
                assert isinstance(cursor, WholeCursor)
                calls = Calls(cursor._pgconn)
                cursor._pgconn = cast(Any, calls)
                rows = cursor.execute(WIDE, (500,)).fetchall()
        finally:
            connection.autocommit = False
    assert rows == [(number, "A" * 379) for number in range(1, 501)]
    assert calls.names == ["exec_params"]


def test_the_rows_and_types_are_those_of_the_hubs_cursor(hub_pool: ConnectionPool[Any]) -> None:
    with hub_pool.connection() as connection:
        expected = connection.execute(TYPED, VALUES)
        plain = connection.execute("SELECT 1 AS one, 'x' AS two")
        plain_row = connection.execute(TYPED, VALUES).fetchone()
        with whole_results(connection):
            found = connection.execute(TYPED, VALUES)
            assert found.fetchall() == expected.fetchall()
            binary = connection.execute(TYPED, VALUES, binary=True)
            assert binary.fetchone() == plain_row
            bare = connection.execute("SELECT 1 AS one, 'x' AS two", prepare=True)
            assert bare.fetchall() == plain.fetchall() == [(1, "x")]
            assert [column.name for column in bare.description or ()] == ["one", "two"]
            changed = connection.execute(
                "INSERT INTO hub.principal (id, kind, created_at) VALUES (%(id)s, 'user', %(at)s)",
                {"id": VALUES["id"], "at": VALUES["at"]},
            )
            assert (changed.description, changed.statusmessage, changed.rowcount) == (None, "INSERT 0 1", 1)


def test_a_statement_outside_autocommit_begins_a_transaction(hub_pool: ConnectionPool[Any]) -> None:
    with hub_pool.connection() as connection, whole_results(connection):
        first = connection.execute("SELECT now()").fetchone()
        assert connection.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS
        assert connection.execute("SELECT now()").fetchone() == first
        connection.rollback()
        assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


def test_an_error_is_psycopgs_own_and_the_connection_goes_on(hub_pool: ConnectionPool[Any]) -> None:
    with hub_pool.connection() as connection:
        connection.autocommit = True
        try:
            with whole_results(connection):
                with pytest.raises(psycopg.errors.UndefinedTable):
                    connection.execute("SELECT * FROM hub.no_such_table WHERE id = %s", (1,))
                assert connection.execute("SELECT 1").fetchone() == (1,)
        finally:
            connection.autocommit = False


def test_the_cursors_of_before_come_back_also_after_an_error(hub_pool: ConnectionPool[Any]) -> None:
    with hub_pool.connection() as connection:
        with whole_results(connection):
            assert isinstance(connection.cursor(), WholeCursor)
        assert connection.cursor_factory is timing.TimedCursor
        with pytest.raises(RuntimeError), whole_results(connection):
            raise RuntimeError("the work failed")
        assert connection.cursor_factory is timing.TimedCursor


def test_the_statement_is_timed_once_under_its_owner(hub_pool: ConnectionPool[Any], figures: timing.Timings) -> None:
    """The `BEGIN` before it is part of it, as for the hub's own cursor (`TimedConnection.inside_statement`), and the
    time covers the server's work."""
    with timing.attributed("whole", "task"), hub_pool.connection() as connection, whole_results(connection):
        connection.execute("SELECT pg_sleep(0.05)")
    mine = {item.shape.text: item for item in figures.snapshot().statements if item.owner == "task whole"}
    [slept] = [item for text, item in mine.items() if "pg_sleep" in text]
    assert slept.count == 1
    assert slept.largest >= 0.05
    assert "BEGIN" not in mine
