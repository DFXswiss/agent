"""U-HUB-device-api (rehearsal): the device state read ahead on every new connection of the device lane
(`agent_hub.device.rehearsal`, V1 of the hub call inventory, ADR-1191): its statements are prepared and through their
first plans before a request borrows the connection, it changes nothing, and it never keeps the lane from opening."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.db import pool as pool_module
from agent_hub.device import rehearsal, state
from agent_hub.device.rehearsal import DEVICES, RUNS, Rehearsal, State
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import Actor

PREPARED = "SELECT statement, generic_plans + custom_plans FROM pg_prepared_statements"


@pytest.fixture
def connection(migrated_db: HubDatabase) -> Iterator[psycopg.Connection[Any]]:
    """A connection of its own, configured as the device lane configures it before the rehearsal."""
    with psycopg.connect(migrated_db.writer_url) as found:
        pool_module.configure(found)
        yield found


def seen(fleet: Fleet, device: Actor) -> None:
    """The device connected once."""
    now = fleet.hub.clock()
    fleet.execute(
        "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
        " VALUES (%s, 'test', %s, %s)",
        device.id,
        now,
        now,
    )


def prepared(connection: psycopg.Connection[Any]) -> dict[str, int]:
    """The prepared statements of the connection and how often each was planned or run."""
    found = {str(text): int(runs) for text, runs in connection.execute(PREPARED, prepare=False).fetchall()}
    connection.rollback()
    return found


def lent_as_before(connection: psycopg.Connection[Any], threshold: int | None) -> None:
    """The connection is idle, prepares as before and kept no setting of the rehearsal."""
    assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    assert connection.prepare_threshold == threshold
    row = connection.execute(
        "SELECT current_setting('lock_timeout'), current_setting('transaction_read_only')", prepare=False
    ).fetchone()
    connection.rollback()
    assert row == ("0", "off")


def test_every_statement_of_the_state_is_prepared_before_the_first_request(
    fleet: Fleet, connection: psycopg.Connection[Any]
) -> None:
    device, _ = fleet.platform_device()
    seen(fleet, device)
    with fleet.hub.pool.connection() as other:  # what the process keeps, such as verified logs, is read once
        state.active_state(other, UUID(device.id), fleet.hub.config, fleet.hub.clock(), device_kind="platform")
    kept, threshold = State(), connection.prepare_threshold
    Rehearsal(fleet.hub.config, fleet.hub.clock, kept=kept)(connection)
    served = kept.served()
    assert served is not None
    assert (served["prepared"], served["failed"], served["skipped"]) == (1, 0, 0)
    assert served["last_at"] == format_time(fleet.hub.clock())
    assert served["last_ms"] >= 0
    lent_as_before(connection, threshold)
    before = prepared(connection)
    assert len(before) > 20
    assert min(before.values()) >= RUNS, before  # past PostgreSQL's five custom plans, every one
    # a request then prepares and plans nothing new
    with connection.transaction():
        answer = state.active_state(
            connection, UUID(device.id), fleet.hub.config, fleet.hub.clock(), device_kind="platform"
        )
    assert answer["state"] == "active"
    assert set(prepared(connection)) == set(before)


def test_one_active_device_of_each_kind_is_read(fleet: Fleet, connection: psycopg.Connection[Any]) -> None:
    first, _ = fleet.platform_device()
    second, _ = fleet.platform_device()
    never, _ = fleet.platform_device()
    decertified, _ = fleet.platform_device()
    own = fleet.org_device(fleet.world.public_org(), {})
    for device in (first, second, decertified, own):
        seen(fleet, device)
    fleet.execute("UPDATE hub.device SET state = 'decertified' WHERE id = %s", decertified.id)
    found = {str(kind): str(device) for device, kind in connection.execute(DEVICES).fetchall()}
    connection.rollback()
    assert set(found) == {"platform", "org"}
    assert found["org"] == own.id
    assert found["platform"] in {first.id, second.id}
    assert never.id not in found.values()


def test_a_hub_without_a_device_has_nothing_to_rehearse(fleet: Fleet, connection: psycopg.Connection[Any]) -> None:
    kept, threshold = State(), connection.prepare_threshold
    assert kept.served() is None
    Rehearsal(fleet.hub.config, fleet.hub.clock, kept=kept)(connection)
    assert kept.served() == {"prepared": 0, "failed": 0, "skipped": 1, "last_at": None, "last_ms": None}
    lent_as_before(connection, threshold)


def test_a_failure_is_counted_and_the_connection_is_lent(
    fleet: Fleet,
    connection: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A statement that fails leaves the connection as the lane lends it without the rehearsal; the line in the log
    names the class and the SQLSTATE, never the message, which can hold a value."""
    device, _ = fleet.platform_device()
    seen(fleet, device)

    def fails(connection: psycopg.Connection[Any], *_args: Any, **_kwargs: Any) -> None:
        connection.execute("SELECT 'a value of a row'::integer")

    monkeypatch.setattr(state, "active_state", fails)
    kept, threshold = State(), connection.prepare_threshold
    with caplog.at_level(logging.WARNING, logger=rehearsal.LOG.name):
        Rehearsal(fleet.hub.config, fleet.hub.clock, kept=kept)(connection)
    assert kept.served() == {"prepared": 0, "failed": 1, "skipped": 0, "last_at": None, "last_ms": None}
    lent_as_before(connection, threshold)
    assert [record.getMessage() for record in caplog.records] == [
        "rehearsal failed error=InvalidTextRepresentation sqlstate=22P02"
    ]


def test_a_locked_table_never_holds_the_lane(
    fleet: Fleet, connection: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """Behind an `ACCESS EXCLUSIVE` lock the rehearsal ends after `LOCK_TIMEOUT` and the connection is lent."""
    device, _ = fleet.platform_device()
    seen(fleet, device)
    kept, threshold = State(), connection.prepare_threshold
    with psycopg.connect(migrated_db.owner_url) as holder:
        holder.execute("LOCK TABLE hub.device_stream IN ACCESS EXCLUSIVE MODE")
        Rehearsal(fleet.hub.config, fleet.hub.clock, kept=kept)(connection)
        holder.rollback()
    assert kept.failed == 1
    lent_as_before(connection, threshold)


def test_a_broken_connection_goes_back_to_the_pool_as_broken(
    fleet: Fleet, connection: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    device, _ = fleet.platform_device()
    seen(fleet, device)

    def breaks(connection: psycopg.Connection[Any], *_args: Any, **_kwargs: Any) -> None:
        connection.close()
        raise psycopg.OperationalError("the connection is lost")

    monkeypatch.setattr(state, "active_state", breaks)
    kept = State()
    with pytest.raises(psycopg.OperationalError):
        Rehearsal(fleet.hub.config, fleet.hub.clock, kept=kept)(connection)
    assert kept.failed == 1
