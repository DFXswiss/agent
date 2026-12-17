"""U-HUB-gate (ADR-1191 section 4, `agent_hub.http.nonces`, "No wait for the disk" and "One round trip"): the nonce of
a signed request is recorded by one statement in autocommit, whose commit does not wait for the flush of the
write-ahead log (`synchronous_commit` off for that transaction only), so no request waits for the disk before its work
and the nonce costs one round trip; the replay check is unchanged, a nonce used again after the window replaces its
expired row, and a later synchronous commit carries the nonce to the disk."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any, cast

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.http import nonces, timing
from tests.platform.hub.conftest import FixedClock

KEY = "device.0123456789abcdef0123456789abcdef"
Pool = ConnectionPool[psycopg.Connection[Any]]


def setting(connection: psycopg.Connection[Any]) -> str:
    row = connection.execute("SELECT pg_catalog.current_setting('synchronous_commit')").fetchone()
    assert row is not None
    return str(row[0])


class Spy:
    """A lent connection that records every statement with the connection's autocommit at that moment."""

    connection: psycopg.Connection[Any]
    calls: list[tuple[Any, bool]]

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        object.__setattr__(self, "connection", connection)
        object.__setattr__(self, "calls", [])

    def __getattr__(self, name: str) -> Any:
        return getattr(self.connection, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self.connection, name, value)

    def execute(self, query: Any, params: Any = None) -> Any:
        self.calls.append((query, self.connection.autocommit))
        if self.breaks:  # the connection breaks under the statement
            self.connection.close()
        return self.connection.execute(query, params)

    breaks = False


class SpyPool:
    """A pool that lends the connections of `pool` as `Spy`s (with `breaks`: each breaks under its statement)."""

    def __init__(self, pool: Pool, *, breaks: bool = False) -> None:
        self.pool, self.breaks, self.lent = pool, breaks, cast(list[Spy], [])

    @contextmanager
    def connection(self) -> Iterator[Spy]:
        with self.pool.connection() as connection:
            spy = Spy(connection)
            object.__setattr__(spy, "breaks", self.breaks)
            self.lent.append(spy)
            yield spy


def test_the_nonce_is_one_statement_in_autocommit(hub_pool: Pool, clock: FixedClock) -> None:
    """One statement, run in autocommit (its own transaction), and the connection handed back as it was lent."""
    spy = SpyPool(hub_pool)
    assert nonces.insert_nonce(cast(Pool, spy), KEY, "n1", clock())
    [lent] = spy.lent
    assert lent.calls == [(nonces.INSERT, True)]
    assert lent.connection.autocommit is False
    # the replay check is the same: the nonce is visible at once, the second use is refused
    assert not nonces.insert_nonce(cast(Pool, spy), KEY, "n1", clock())
    assert spy.lent[1].connection.autocommit is False


def test_the_nonce_costs_one_round_trip_besides_the_pools_check(hub_pool: Pool, clock: FixedClock) -> None:
    """The hub's own statement figures (`agent_hub.http.timing`) of one recorded nonce: the insert, no `BEGIN`, no
    `COMMIT` and no `DELETE`; besides it at most the pool's check of the lent connection (its empty query), which the
    pool's check sends only where it checks with a round trip."""
    owner = "nonce round trips"
    with timing.attributed(owner):
        assert nonces.insert_nonce(hub_pool, KEY, "n2", clock())
    found = {
        item.shape.text: item.count for item in timing.TIMINGS.snapshot().statements if item.owner == f"job {owner}"
    }
    assert found.pop(timing.EMPTY_STATEMENT, 1) == 1
    assert found == {timing.shape_of(nonces.INSERT).text: 1}


def test_a_broken_connection_is_left_to_the_pool(hub_pool: Pool, clock: FixedClock) -> None:
    """A connection that broke is closed: its autocommit is not touched (the pool discards it), and the failure goes
    to the caller (the gate answers it as an error, no request passes without its nonce)."""
    spy = SpyPool(hub_pool, breaks=True)
    with pytest.raises(psycopg.OperationalError):
        nonces.insert_nonce(cast(Pool, spy), KEY, "n3", clock())
    [lent] = spy.lent
    assert lent.calls == [(nonces.INSERT, True)]
    assert lent.connection.closed
    assert lent.connection.autocommit is True  # left as it was: the pool discards a closed connection


def test_the_setting_ends_with_the_nonces_transaction(writer: psycopg.Connection[Any], clock: FixedClock) -> None:
    """`set_config(..., true)`: only the nonce's transaction commits asynchronously; the connection's next
    transaction (another request's work on the same pooled connection) commits synchronously again."""
    cutoff = clock() - timedelta(seconds=nonces.NONCE_WINDOW_SECONDS)
    assert setting(writer) == "on"
    with writer.transaction():
        assert writer.execute(nonces.INSERT, (KEY, "n4", clock(), cutoff)).fetchone() == (1,)
        assert setting(writer) == "off"
    assert setting(writer) == "on"
    with writer.transaction():  # a replay inserts nothing
        assert writer.execute(nonces.INSERT, (KEY, "n4", clock(), cutoff)).fetchone() is None
    assert setting(writer) == "on"


def test_a_nonce_used_again_after_the_window_replaces_its_row(
    hub_pool: Pool, writer: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """No request deletes other keys' expired rows any more (the purge job does); a nonce of the same key used again
    after the window is accepted as before and replaces its own expired row, inside the window it is a replay."""
    first = clock()
    assert nonces.insert_nonce(hub_pool, KEY, "n5", first)
    later = first + timedelta(seconds=nonces.NONCE_WINDOW_SECONDS + 1)
    assert nonces.insert_nonce(hub_pool, KEY, "n5", later)
    rows = writer.execute("SELECT seen_at FROM hub.request_nonce WHERE key_id = %s AND nonce = 'n5'", (KEY,)).fetchall()
    assert rows == [(later,)]
    assert not nonces.insert_nonce(hub_pool, KEY, "n5", later + timedelta(seconds=1))
    # an expired row of another key stays until the purge job removes it
    other = "device.fedcba9876543210fedcba9876543210"
    assert nonces.insert_nonce(hub_pool, other, "n6", first)
    assert nonces.insert_nonce(hub_pool, KEY, "n7", later)
    assert writer.execute("SELECT count(*) FROM hub.request_nonce WHERE key_id = %s", (other,)).fetchone() == (1,)
    assert nonces.purge_nonces(hub_pool, later) == 1


def test_a_later_synchronous_commit_puts_the_nonce_on_the_disk(
    hub_pool: Pool, writer: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """The write a signed request makes commits synchronously after its nonce: PostgreSQL flushes the log up to that
    later commit, so the nonce's commit record is on the disk before the write's answer leaves."""
    assert nonces.insert_nonce(hub_pool, KEY, "n8", clock())
    [(written,)] = writer.execute("SELECT pg_catalog.pg_current_wal_insert_lsn()").fetchall()
    with writer.transaction():  # a synchronous commit of another transaction, as a request's own write
        writer.execute(
            "INSERT INTO hub.request_nonce (key_id, nonce, seen_at) VALUES (%s, %s, %s)", (KEY, "n9", clock())
        )
    [(flushed,)] = writer.execute(
        "SELECT pg_catalog.pg_current_wal_flush_lsn() >= %s::pg_lsn", (str(written),)
    ).fetchall()
    assert flushed is True
