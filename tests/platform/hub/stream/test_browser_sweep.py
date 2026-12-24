"""U-HUB-stream sweep (KOR-44, ADR-1191, F-PR2681 of the hub call inventory): the sweep of the task `live.leases`
(`agent_hub.stream.browser.sweep`) deletes only expired leases and frames without a valid lease that no other
transaction holds, so it waits for no row lock - a frame post's `FOR SHARE` of a lease with its frame, another
process's uncommitted renewal - and leaves exactly those rows to its next round; it reads one page of `SWEEP_LIMIT`
rows per table and round, forward by the primary key, so more rows than one page go over rounds and none is lost."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.stream import browser
from tests.platform.hub.conftest import HubDatabase

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
EXPIRED = NOW - timedelta(seconds=1)
VALID = NOW + timedelta(seconds=browser.LEASE_SECONDS)
WAIT_SECONDS = 10.0
"""How long a round may take before the test calls it waiting for a lock (a round takes milliseconds)."""

Pool = ConnectionPool[psycopg.Connection[Any]]


def _lease(connection: psycopg.Connection[Any], session: uuid.UUID, until: datetime, instance: str = "p") -> None:
    connection.execute(
        "INSERT INTO hub.browser_watch (session_id, instance, until, kbps) VALUES (%s, %s, %s, 1000)",
        (session, instance, until),
    )


def _frame(connection: psycopg.Connection[Any], session: uuid.UUID) -> None:
    connection.execute(
        "INSERT INTO hub.browser_live (session_id, browser_id, seq, frame, received_at)"
        " VALUES (%s, 'br-0123456789ab', 0, '{}', %s)",
        (session, NOW),
    )


def _left(pool: Pool) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    """The sessions with a lease, and those with a frame."""
    with pool.connection() as connection:
        leases = {row[0] for row in connection.execute("SELECT session_id FROM hub.browser_watch").fetchall()}
        frames = {row[0] for row in connection.execute("SELECT session_id FROM hub.browser_live").fetchall()}
    return leases, frames


def _round(pool: Pool, after: browser.Swept) -> browser.Swept:
    """One sweep in its own transaction, in a thread that must end within `WAIT_SECONDS`: a sweep that waited for a
    lock the test holds would not."""
    done: list[browser.Swept] = []

    def run() -> None:
        with pool.connection() as connection, connection.transaction():
            done.append(browser.sweep(connection, NOW, after))

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(WAIT_SECONDS)
    assert not worker.is_alive(), "the sweep waits for a lock"
    return done[0]


@pytest.fixture
def holders(migrated_db: HubDatabase) -> Iterator[tuple[psycopg.Connection[Any], psycopg.Connection[Any]]]:
    """Two writer connections whose transactions the test keeps open."""
    with (
        migrated_db.connect(migrated_db.writer_role) as share,
        migrated_db.connect(migrated_db.writer_role) as renewal,
    ):
        yield share, renewal


def test_a_sweep_waits_for_no_held_row_and_the_next_round_takes_it(
    hub_pool: Pool, holders: tuple[psycopg.Connection[Any], psycopg.Connection[Any]]
) -> None:
    posted, renewed, plain, watched = (uuid.uuid4() for _ in range(4))
    with hub_pool.connection() as connection:
        for session in (posted, renewed, plain):
            _lease(connection, session, EXPIRED)
        _lease(connection, watched, VALID)
        for session in (posted, plain, watched):
            _frame(connection, session)
    share, renewal = holders
    # a frame post that read the lease while it was valid (`post_live`: `FOR SHARE`) and replaces its frame
    share.execute("SELECT 1 FROM hub.browser_watch WHERE session_id = %s FOR SHARE", (posted,))
    share.execute("UPDATE hub.browser_live SET seq = 1 WHERE session_id = %s", (posted,))
    # another process renews its expired lease and has not committed yet
    renewal.execute("UPDATE hub.browser_watch SET until = %s WHERE session_id = %s", (VALID, renewed))
    first = _round(hub_pool, browser.Swept())
    assert (first.leases, first.frames) == (1, 1)  # only `plain`'s lease and frame: nobody holds them
    assert _left(hub_pool) == ({posted, renewed, watched}, {posted, watched})
    assert (first.lease, first.frame) == (None, None)  # a short page: the next round starts at the start
    share.rollback()
    renewal.rollback()  # the renewal does not happen: its lease stays expired
    second = _round(hub_pool, first)
    assert (second.leases, second.frames) == (2, 1)
    assert _left(hub_pool) == ({watched}, {watched})  # the valid lease and its frame stay
    assert _round(hub_pool, second) == browser.Swept()


def test_a_committed_renewal_keeps_its_lease(
    hub_pool: Pool, holders: tuple[psycopg.Connection[Any], psycopg.Connection[Any]]
) -> None:
    renewed = uuid.uuid4()
    with hub_pool.connection() as connection:
        _lease(connection, renewed, EXPIRED)
        _frame(connection, renewed)
    _share, renewal = holders
    renewal.execute("UPDATE hub.browser_watch SET until = %s WHERE session_id = %s", (VALID, renewed))
    first = _round(hub_pool, browser.Swept())
    assert (first.leases, first.frames) == (0, 1)  # the frame had no valid lease at `NOW`: no reader sees it
    renewal.commit()
    assert _round(hub_pool, first) == browser.Swept()
    assert _left(hub_pool) == ({renewed}, set())


def test_more_rows_than_one_page_are_swept_over_rounds_and_none_is_lost(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(browser, "SWEEP_LIMIT", 4)
    expired = {uuid.uuid4() for _ in range(11)}
    valid = {uuid.uuid4() for _ in range(3)}
    orphans = {uuid.uuid4() for _ in range(9)}
    with hub_pool.connection() as connection:
        for session in expired:
            _lease(connection, session, EXPIRED)
        for session in valid:
            _lease(connection, session, VALID)
            _frame(connection, session)
        for session in orphans:
            _frame(connection, session)
    position = browser.Swept()
    rounds: list[browser.Swept] = []
    while _left(hub_pool) != (valid, valid):
        assert len(rounds) < 4, rounds  # 14 leases and 12 frames: one lap of four pages each
        position = _round(hub_pool, position)
        rounds.append(position)
        assert position.leases <= 4
        assert position.frames <= 4
    assert sum(found.leases for found in rounds) == len(expired)
    assert sum(found.frames for found in rounds) == len(orphans)
    assert rounds[0].lease is not None  # a full page: the next round goes on after its last key
    assert rounds[0].frame is not None
