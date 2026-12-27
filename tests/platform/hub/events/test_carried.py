"""U-HUB-events (notifications after the commit, #3300): on a connection whose process runs a live bus the storing
transaction runs no `pg_notify`; its notifications wait on the connection and go to the bus once it is committed, and
those of a rolled back transaction or savepoint never do."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg import Rollback

from agent_hub.db.pool import HubPool
from agent_hub.events import notify
from agent_hub.events.store import append_events
from agent_hub.http.timing import TimedConnection
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.events.support import Scene


@pytest.fixture
def sent() -> list[str]:
    """What the connection handed over, in its order."""
    return []


@pytest.fixture
def timed(scene: Scene, sent: list[str]) -> Iterator[TimedConnection]:
    """A lent connection of the hub's pool that hands its notifications to `sent` in place of the live bus."""
    with scene.world.hub.pool.connection() as connection:
        assert isinstance(connection, TimedConnection)
        assert notify.carried(connection)  # the running hub's bus carries its pool's notifications
        connection.carrier = sent.extend
        yield connection


def _store(scene: Scene, connection: psycopg.Connection[Any]) -> str:
    """Store one event; its notification."""
    hub = scene.world.hub
    event = scene.wg_event(scene.writer)
    [stored] = append_events(
        connection, [event], scene.writer.id, now=hub.clock(), root_key=hub.config.platform_root_key
    )
    return notify.payload(stored)


def _given_up(scene: Scene, connection: psycopg.Connection[Any], error: Exception) -> None:
    """Store one event in a block that `error` leaves."""
    with connection.transaction():
        _store(scene, connection)
        raise error


def test_the_storing_transaction_does_not_notify_itself(
    scene: Scene, timed: TimedConnection, sent: list[str], migrated_db: HubDatabase
) -> None:
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as listener:
        listener.execute(f"LISTEN {notify.CHANNEL}")
        with timed.transaction():
            text = _store(scene, timed)
            assert sent == []  # not before the commit
        assert sent == [text]
        assert list(listener.notifies(timeout=0.3, stop_after=1)) == []


def test_every_way_to_commit_hands_over_and_every_rollback_drops(
    scene: Scene, timed: TimedConnection, sent: list[str]
) -> None:
    kept = [_store(scene, timed)]  # a transaction psycopg began itself
    with timed.transaction():  # a savepoint of it
        kept.append(_store(scene, timed))
    assert sent == []
    _given_up(scene, timed, Rollback())  # swallowed by the block: the savepoint is gone, the rest stays
    timed.commit()
    assert sent == kept
    sent.clear()
    _store(scene, timed)
    timed.rollback()
    with timed.transaction(force_rollback=True):
        _store(scene, timed)
    with pytest.raises(ValueError, match="given up"):
        _given_up(scene, timed, ValueError("given up"))
    timed.commit()
    assert sent == []


def test_a_failed_transaction_that_ends_without_an_error_hands_over_nothing(
    scene: Scene, timed: TimedConnection, sent: list[str]
) -> None:
    _store(scene, timed)
    with pytest.raises(psycopg.errors.DivisionByZero):
        timed.execute("SELECT 1 / 0")
    timed.commit()  # the server rolls back and reports no error
    with timed.transaction():
        _store(scene, timed)
        with pytest.raises(psycopg.errors.DivisionByZero):
            timed.execute("SELECT 1 / 0")
    assert sent == []
    assert timed.held == ()


def _twice(scene: Scene, connection: psycopg.Connection[Any]) -> None:
    """Store one event beside two rows whose unique constraint is checked only at the commit."""
    _store(scene, connection)
    connection.execute("INSERT INTO deferring.item VALUES (1), (1)")


def _twice_in_a_block(scene: Scene, connection: psycopg.Connection[Any]) -> None:
    with connection.transaction():
        _twice(scene, connection)


def test_a_commit_that_fails_itself_hands_over_nothing(
    scene: Scene, timed: TimedConnection, sent: list[str], migrated_db: HubDatabase
) -> None:
    with migrated_db.admin() as admin:
        admin.execute("CREATE SCHEMA deferring")
        admin.execute("CREATE TABLE deferring.item (id integer UNIQUE DEFERRABLE INITIALLY DEFERRED)")
        admin.execute("GRANT USAGE ON SCHEMA deferring TO PUBLIC")
        admin.execute("GRANT INSERT ON deferring.item TO PUBLIC")
    _twice(scene, timed)
    with pytest.raises(psycopg.errors.UniqueViolation):
        timed.commit()
    assert timed.held == ()
    with pytest.raises(psycopg.errors.UniqueViolation):
        _twice_in_a_block(scene, timed)
    assert timed.held == ()
    assert sent == []
    with timed.transaction():
        text = _store(scene, timed)
    assert sent == [text]  # the connection hands over again


def test_without_a_carrier_nothing_stays_held(scene: Scene, timed: TimedConnection, sent: list[str]) -> None:
    _store(scene, timed)
    timed.carrier = None
    timed.commit()
    assert (sent, timed.held) == ([], ())


def test_a_commit_in_a_pipeline_hands_over_once_it_is_done(
    scene: Scene, timed: TimedConnection, sent: list[str]
) -> None:
    with timed.pipeline(), timed.transaction():
        text = _store(scene, timed)
        assert sent == []
    timed.commit()
    assert sent == [text]


def test_the_pool_sets_the_carrier_of_both_lanes_at_every_lending(sent: list[str]) -> None:
    pool, general = HubPool("", open=False), HubPool("", open=False)
    pool.general = general
    pool.carry(sent.extend)
    assert (pool.carrier, general.carrier) == (sent.extend, sent.extend)
    pool.carry(None)
    assert (pool.carrier, general.carrier) == (None, None)
