"""U-HUB-device-api (rehearsal): what the hub does ahead at its start for the first requests of a process
(`agent_hub.device.rehearsal`, `agent_hub.app`, V1 of the hub call inventory, ADR-1191). The connections of the device
calls have the statements of the device state prepared before the hub listens; the limit of the preparation and a
failure leave connections unprepared, counted, and the hub starts; a connection opened later in place of one that
reached its age is prepared before it is lent, one in place of a broken one or one that dropped them by the first read
of the state on it (`agent_hub.device.routes`); and the backend of the asynchronous library is loaded."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from starlette.testclient import TestClient

from agent_core.record.connection import parse_connection_string
from agent_hub import cli
from agent_hub.app import create_app
from agent_hub.db.pool import DEVICE_POOL_MAX, HubPool, open_served_pool
from agent_hub.device import rehearsal, routes, state
from agent_hub.device.rehearsal import DEVICES, prepare
from agent_hub.device.routes import STATE_SNAPSHOT
from agent_hub.http import maximum, timing
from agent_hub.operations import rehearsal as registration
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.device.varied_state import Varied
from tests.platform.hub.orgs.support import Actor

PREPARED = "SELECT statement, generic_plans, custom_plans FROM pg_prepared_statements"
STATEMENTS = 20
"""More statements than any other work at the start prepares, fewer than the device state runs."""

PREPARE_THRESHOLD = 5
"""psycopg's own: a statement is prepared at its sixth use."""


@pytest.fixture(autouse=True)
def state_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The connections of these tests hold the statements of the device state alone: those of a registration, which the
    warm-up prepares on both lanes, are `tests/platform/hub/operations/test_registration_rehearsal.py`'s."""
    monkeypatch.setattr(registration, "prepare", lambda _connection: None)


@pytest.fixture
def lane(migrated_db: HubDatabase) -> Iterator[HubPool]:
    """The pools of the served hub, as the app opens them, before the preparation."""
    pool = open_served_pool(parse_connection_string(migrated_db.writer_url), timeout=30)
    try:
        yield pool
    finally:
        pool.close()


@pytest.fixture
def lines(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    """The records of the logger of the line, also while the served hub's log configuration keeps them from the root
    logger (`propagate` false)."""
    logger = logging.getLogger(rehearsal.LOGGER)
    level = logger.level
    logger.addHandler(caplog.handler)
    logger.setLevel(logging.INFO)
    try:
        yield caplog
    finally:
        logger.removeHandler(caplog.handler)
        logger.setLevel(level)


def written(lines: pytest.LogCaptureFixture) -> tuple[str, dict[str, str]]:
    """The one line `hub.device_connections` that was written: its level and its fields."""
    [record] = list({id(item): item for item in lines.records if item.name == rehearsal.LOGGER}.values())
    name, *fields = record.getMessage().split(" ")
    assert name == "hub.device_connections"
    return record.levelname, dict(field.split("=", 1) for field in fields)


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


def connected(fleet: Fleet) -> Actor:
    """A platform device that connected once."""
    device, _ = fleet.platform_device()
    seen(fleet, device)
    return device


def planned(connection: psycopg.Connection[Any]) -> dict[str, tuple[int, int]]:
    """The prepared statements of the connection and how often each ran with its one plan for all values and with a plan
    made for its values. It commits its read, so the connection is idle."""
    found = {str(text): (int(one), int(own)) for text, one, own in connection.execute(PREPARED, prepare=False)}
    connection.commit()
    return found


def lane_plans(pool: HubPool) -> dict[int, dict[str, tuple[int, int]]]:
    """`planned` of every connection of the device lane, by the process ID of its backend."""
    with pool.lane(10) as connections:
        return {connection.info.backend_pid: planned(connection) for connection in connections}


def lent_as_before(connection: psycopg.Connection[Any]) -> None:
    """The connection is idle, prepares and times as every other one and kept no setting of the preparation."""
    assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    assert connection.prepare_threshold == PREPARE_THRESHOLD
    assert connection.cursor_factory is timing.TimedCursor
    row = connection.execute(
        "SELECT current_setting('lock_timeout'), current_setting('statement_timeout'), current_setting('jit'),"
        " current_setting('transaction_read_only'), current_setting('plan_cache_mode')",
        prepare=False,
    ).fetchone()
    default = connection.execute("SELECT reset_val FROM pg_settings WHERE name = 'jit'", prepare=False).fetchone()
    connection.commit()
    assert default is not None
    assert row == ("0", "0", default[0], "off", "auto")


# --- before the hub listens ------------------------------------------------------------------------------------------


def test_the_connections_are_prepared_before_the_hub_listens(fleet: Fleet, lines: pytest.LogCaptureFixture) -> None:
    """uvicorn opens its socket after the start of the app: when the start has ended, before any request, every
    connection of the device lane has the statements of the device state prepared, each with its one plan for all values
    and none planned for its values; the general lane has none. A request then prepares nothing new and plans nothing
    either: its transaction uses those plans."""
    device = connected(fleet)
    config, clock = fleet.hub.config, fleet.hub.clock
    app = create_app(config, clock=clock, jobs=[], run_jobs=False)
    with TestClient(app, base_url=config.public.origin) as client:
        level, fields = written(lines)
        assert (level, fields["prepared"], fields["unprepared"]) == ("INFO", str(DEVICE_POOL_MAX), "0")
        assert (fields["failed"], fields["devices"], fields["error"]) == ("0", "1", "-")
        assert int(fields["ms"]) >= 0
        pool = app.state.hub.pool
        plans = lane_plans(pool)
        assert len(plans) == DEVICE_POOL_MAX
        for found in plans.values():
            assert len(found) > STATEMENTS
            assert all(one > 0 and own == 0 for one, own in found.values()), found
        assert pool.general is not None
        assert all(len(found) < STATEMENTS for found in lane_plans(pool.general).values())
        with pool.lane(10) as connections:
            for connection in connections:
                lent_as_before(connection)
            last = connections[-1]
            before = set(planned(last))
            with last.transaction():
                last.execute(STATE_SNAPSHOT, prepare=False)  # as the route begins
                answer = state.active_state(last, UUID(device.id), config, clock(), device_kind="platform")
            assert answer["state"] == "active"
            after = planned(last)
            assert set(after) == before
            assert all(own == 0 for _one, own in after.values()), after
            lent_as_before(last)
        assert client.get("/v1/health").status_code == 200


def test_each_connection_reads_one_device_per_kind_once(
    fleet: Fleet, lane: HubPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The work of the preparation is fixed: with several devices of both kinds, one read per kind and connection."""
    platform = {connected(fleet).id for _ in range(3)}
    own = fleet.org_device(fleet.world.public_org(), {})
    seen(fleet, own)
    read = state.active_state
    reads: list[tuple[int, str, str]] = []

    def noted(connection: psycopg.Connection[Any], device: UUID, *args: Any, device_kind: str) -> Any:
        reads.append((connection.info.backend_pid, device_kind, str(device)))
        return read(connection, device, *args, device_kind=device_kind)

    monkeypatch.setattr(state, "active_state", noted)
    done = prepare(lane, fleet.hub.config, fleet.hub.clock)
    assert (done.prepared, done.devices, done.error) == (DEVICE_POOL_MAX, 2, None)
    with lane.lane(10) as connections:
        backends = {connection.info.backend_pid for connection in connections}
    assert len(reads) == 2 * DEVICE_POOL_MAX
    assert {(backend, kind) for backend, kind, _device in reads} == {
        (backend, kind) for backend in backends for kind in ("platform", "org")
    }
    [chosen] = {device for _backend, kind, device in reads if kind == "platform"}
    assert chosen in platform
    assert {device for _backend, kind, device in reads if kind == "org"} == {own.id}


def test_a_hub_with_a_pool_of_its_caller_prepares_nothing(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pool belongs to the caller (the other tests of the hub): the app leaves its connections as they are."""

    def refused(*_args: Any) -> None:
        raise AssertionError("the pool of the caller was prepared")

    monkeypatch.setattr(rehearsal, "prepare", refused)
    app = create_app(fleet.hub.config, pool=fleet.hub.pool, clock=fleet.hub.clock, jobs=[], run_jobs=False)
    with TestClient(app, base_url=fleet.hub.config.public.origin) as client:
        assert client.get("/v1/health").status_code == 200


# --- the limit -------------------------------------------------------------------------------------------------------


def test_the_limit_lends_the_rest_unprepared_and_counts_them_and_the_hub_starts(
    fleet: Fleet, lines: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clock of the limit jumps over it while the fourth connection is read: three are prepared, the others
    are lent as they are and counted, nothing failed, and the hub starts and answers."""
    connected(fleet)
    read, passed, reads = state.active_state, [0.0], [0]

    def slow(*args: Any, **kwargs: Any) -> Any:
        reads[0] += 1
        if reads[0] == 4:  # the read of the fourth connection takes longer than the limit
            passed[0] = rehearsal.LIMIT_SECONDS
        return read(*args, **kwargs)

    monkeypatch.setattr(state, "active_state", slow)
    monkeypatch.setattr(rehearsal, "monotonic", lambda: passed[0])
    app = create_app(fleet.hub.config, clock=fleet.hub.clock, jobs=[], run_jobs=False)
    with TestClient(app, base_url=fleet.hub.config.public.origin) as client:
        level, fields = written(lines)
        rest = DEVICE_POOL_MAX - 3
        assert level == "WARNING"
        assert fields == {
            "prepared": "3", "unprepared": str(rest), "failed": "0", "devices": "1", "ms": "5000", "error": "-"
        }  # fmt: skip
        assert reads[0] == 4  # no read after the limit
        plans = lane_plans(app.state.hub.pool)
        assert len(plans) == DEVICE_POOL_MAX  # all of them are lent
        assert sorted(len(found) > STATEMENTS for found in plans.values()) == [False] * rest + [True] * 3
        with app.state.hub.pool.lane(10) as connections:
            for connection in connections:
                lent_as_before(connection)
        assert client.get("/v1/health").status_code == 200


def test_no_statement_starts_after_the_limit(
    fleet: Fleet, lane: HubPool, lines: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limit holds inside a read too: a read of sixty statements ends at the first one after it."""
    connected(fleet)
    passed, ran = [0.0], [0]

    def endless(connection: psycopg.Connection[Any], *_args: Any, **_kwargs: Any) -> None:
        while True:
            connection.execute("SELECT 1")
            ran[0] += 1
            passed[0] += rehearsal.LIMIT_SECONDS / 4

    monkeypatch.setattr(state, "active_state", endless)
    monkeypatch.setattr(rehearsal, "monotonic", lambda: passed[0])
    done = prepare(lane, fleet.hub.config, fleet.hub.clock)
    assert ran[0] == 4
    assert (done.prepared, done.unprepared, done.failed, done.limit_reached) == (0, DEVICE_POOL_MAX, 0, True)
    assert written(lines)[0] == "WARNING"


def test_every_statement_is_bounded_and_reads_only(
    fleet: Fleet, lane: HubPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The settings the reads run under: a statement that takes longer than its timeout ends by itself, so the one that
    runs when the limit is reached cannot hold the start up, and its connection is counted as failed."""
    connected(fleet)
    found: list[tuple[Any, ...] | None] = []

    def sleeps(connection: psycopg.Connection[Any], *_args: Any, **_kwargs: Any) -> None:
        found.append(
            connection.execute(
                "SELECT current_setting('statement_timeout'), current_setting('lock_timeout'), current_setting('jit'),"
                " current_setting('transaction_read_only'), current_setting('transaction_isolation'),"
                " current_setting('plan_cache_mode')"
            ).fetchone()
        )
        connection.execute("SELECT pg_sleep(60)")

    monkeypatch.setattr(state, "active_state", sleeps)
    short = rehearsal.BEGIN.replace(rehearsal.STATEMENT_TIMEOUT, "20ms")  # the test itself stays within the maximum
    assert short != rehearsal.BEGIN
    monkeypatch.setattr(rehearsal, "BEGIN", short)
    done = prepare(lane, fleet.hub.config, fleet.hub.clock)
    assert (done.prepared, done.failed, done.error) == (0, DEVICE_POOL_MAX, "QueryCanceled:57014")
    assert set(found) == {("20ms", rehearsal.LOCK_TIMEOUT, "off", "on", "repeatable read", "force_generic_plan")}


def test_a_statement_is_stopped_at_its_maximum_and_not_before() -> None:
    """A statement within its maximum never leaves a connection unprepared, and none runs longer than it."""
    assert f"{maximum.DEFAULT_MS:g}ms" == rehearsal.STATEMENT_TIMEOUT


# --- a connection that is not prepared while the hub serves ----------------------------------------------------------


class Lends:
    """A pool that lends one connection, so a test knows which one a read of the route runs on."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.lent = connection

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[Any]]:
        yield self.lent


def state_read(fleet: Fleet, device: Actor, connection: psycopg.Connection[Any]) -> dict[str, Any]:
    """One read of the device's state on `connection`, through the function of the route `GET /v1/device/state`."""
    context: Any = SimpleNamespace(pool=Lends(connection), config=fleet.hub.config, clock=fleet.hub.clock)
    return dict(json.loads(asyncio.run(routes._coalesced_state(context, UUID(device.id), "platform"))))


COUNTING = "SELECT (SELECT count(*) FROM ("
"""The start of the statement that counts the rows of the lists (`agent_hub.db.kept.foresee`)."""


def only_counted(prepared: dict[str, Any], expected: set[str]) -> None:
    """A request's read prepared the statements of the preparation, but for lists the counting statement holds."""
    assert set(prepared) < expected
    [counting] = [re.sub(r"\$\d+", "?", text) for text in prepared if text.startswith(COUNTING)]
    for text in expected - set(prepared):
        assert f"({re.sub(r'\$\d+', '?', text)})" in counting, text


def test_a_rollback_keeps_every_statement(fleet: Fleet, lane: HubPool) -> None:
    """A connection whose transaction rolls back, or whose savepoint does while the transaction goes on and commits,
    keeps its prepared statements (`agent_hub.db.statements`), and the next read of the state plans none."""
    device = connected(fleet)
    prepare(lane, fleet.hub.config, fleet.hub.clock)
    with lane.lane(10) as connections:
        whole, savepoint, *_others, untouched = connections
        expected = set(planned(untouched))
        assert len(expected) > STATEMENTS
        with whole.transaction(force_rollback=True):
            whole.execute("SELECT 1")
        with savepoint.transaction(), savepoint.transaction(force_rollback=True):  # the outer one commits
            savepoint.execute("SELECT 1")
        for rolled in (whole, savepoint):
            assert set(planned(rolled)) == expected
            assert state_read(fleet, device, rolled)["state"] == "active"
            found = planned(rolled)
            assert set(found) == expected
            assert all(own == 0 for _one, own in found.values()), found


def test_one_read_prepares_every_statement_after_they_were_dropped(fleet: Fleet, lane: HubPool) -> None:
    """On a connection that dropped its prepared statements one read of the state leaves all of its statements prepared,
    the same as on one that kept them but for the lists without rows, which it only counts, and the next read uses
    those plans. The other connections keep theirs."""
    device = connected(fleet)
    prepare(lane, fleet.hub.config, fleet.hub.clock)
    with lane.lane(10) as connections:
        dropped, *others, untouched = connections
        expected = set(planned(untouched))
        assert len(expected) > STATEMENTS
        dropped.execute("DEALLOCATE ALL", prepare=False)
        assert planned(dropped) == {}
        assert state_read(fleet, device, dropped)["state"] == "active"
        first = planned(dropped)
        only_counted(first, expected)
        assert all(own == 0 for _one, own in first.values()), first
        state_read(fleet, device, dropped)
        assert {text: one for text, (one, _own) in planned(dropped).items()} == {
            text: 2 * one for text, (one, _own) in first.items()
        }
        lent_as_before(dropped)
        assert all(set(planned(other)) == expected for other in others)


@pytest.mark.parametrize("fails", [False, True])
def test_the_connection_prepares_as_before_after_a_read(
    fleet: Fleet, lane: HubPool, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """Only the read of the state prepares at the first use: its connection goes back with psycopg's own setting, also
    when the read raises, and a statement that ran once on it afterwards is not prepared."""
    device = connected(fleet)
    read = state.active_state
    during: list[int | None] = []
    ends: Any = pytest.raises(RuntimeError, match="the read fails") if fails else nullcontext()

    def noted(connection: psycopg.Connection[Any], *args: Any, **kwargs: Any) -> Any:
        during.append(connection.prepare_threshold)
        found = read(connection, *args, **kwargs)
        if fails:
            raise RuntimeError("the read fails")
        return found

    monkeypatch.setattr(state, "active_state", noted)
    with lane.lane(10) as connections:
        connection = connections[0]
        with ends:
            state_read(fleet, device, connection)
        assert during == [0]
        lent_as_before(connection)
        connection.execute("SELECT 'once'")
        connection.commit()
        left = planned(connection)
        assert "SELECT 'once'" not in left
        assert any(text.startswith(COUNTING) for text in left)


def test_the_count_of_the_lists_is_prepared_for_every_device(fleet: Fleet, lane: HubPool) -> None:
    """The preparation reads one device per kind, and every other device finds the count of its lists prepared: with
    other features, in many organizations or in none, with work or without. The device it reads has a Mac booking that
    passed, which it leaves to the next request to close."""
    varied = Varied(fleet.world)
    varied.grow(4)
    bare, _ = varied.fleet.platform_device()  # the scene's own fleet knows the head of the platform log
    fleet.execute("UPDATE hub.device SET features = '{}' WHERE id = %s", bare.id)
    own = varied.desk.scene.device.id
    fleet.execute("DELETE FROM hub.device_presence WHERE device_id <> ALL(%s::uuid[])", [varied.runner.id, own])
    done = prepare(lane, fleet.hub.config, fleet.hub.clock)
    assert (done.prepared, done.devices, done.error) == (DEVICE_POOL_MAX, 2, None)
    passed = "SELECT count(*) FROM hub.mac_booking WHERE state = 'active' AND ends_at <= %s"
    assert fleet.rows(passed, fleet.hub.clock()) == [(1,)]
    counts = "SELECT statement, parameter_types::text FROM pg_prepared_statements WHERE starts_with(statement, %s)"
    context: Any = SimpleNamespace(config=fleet.hub.config, clock=fleet.hub.clock)
    with lane.lane(10) as connections:
        connection = connections[0]
        context.pool = Lends(connection)
        before = connection.execute(counts, (COUNTING,), prepare=False).fetchall()
        connection.commit()
        assert len(before) == 2  # one per kind
        for device in (*varied.devices.values(), bare):
            kind = "org" if device.id == own else "platform"
            answer = json.loads(asyncio.run(routes._coalesced_state(context, UUID(device.id), kind)))
            assert answer["state"] == "active"
            after = connection.execute(counts, (COUNTING,), prepare=False).fetchall()
            connection.commit()
            assert sorted(after) == sorted(before)
    assert fleet.rows(passed, fleet.hub.clock()) == [(0,)]


def aged(pool: HubPool) -> int:
    """The backend of the connection the pool opens in place of one it closed as one that reached its age."""
    with pool.lane(10) as connections:
        before = {connection.info.backend_pid for connection in connections}
        connections[0].close()
    pool.wait(timeout=30)
    with pool.lane(10) as connections:
        [new] = {connection.info.backend_pid for connection in connections} - before
    return new


def test_a_connection_in_place_of_an_aged_one_is_prepared_before_it_is_lent(
    fleet: Fleet, lane: HubPool, lines: pytest.LogCaptureFixture
) -> None:
    """The opener's thread prepares it as those of the start, and writes no line for it: the first request on it plans
    nothing. The general lane gets none of that."""
    device = connected(fleet)
    prepare(lane, fleet.hub.config, fleet.hub.clock)
    new = aged(lane)
    with lane.lane(10) as connections:
        by_backend = {connection.info.backend_pid: connection for connection in connections}
        found = planned(by_backend[new])
        assert set(found) == set(planned(next(item for pid, item in by_backend.items() if pid != new)))
        assert len(found) > STATEMENTS
        assert by_backend[new].prepared_max == 500
        state_read(fleet, device, by_backend[new])
        assert set(planned(by_backend[new])) == set(found)
        lent_as_before(by_backend[new])
    assert written(lines)[1]["prepared"] == str(DEVICE_POOL_MAX)  # one line, from the start
    assert lane.general is not None
    new = aged(lane.general)
    assert lane_plans(lane.general)[new] == {}


@pytest.mark.parametrize("breaks", [False, True])
def test_a_later_preparation_that_fails_is_written_and_a_working_connection_is_lent(
    fleet: Fleet, lane: HubPool, lines: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, breaks: bool
) -> None:
    """A failed read leaves the connection unprepared; one that broke is replaced by another, which is prepared."""
    connected(fleet)
    prepare(lane, fleet.hub.config, fleet.hub.clock)
    lines.clear()
    read, failed = state.active_state, [0]

    def fails(connection: psycopg.Connection[Any], *args: Any, **kwargs: Any) -> Any:
        if failed[0]:
            return read(connection, *args, **kwargs)
        failed[0] += 1
        if breaks:
            connection.close()
        raise psycopg.OperationalError("the read fails")

    monkeypatch.setattr(state, "active_state", fails)
    new = aged(lane)
    found = lane_plans(lane)[new]
    assert (len(found) > STATEMENTS) is breaks
    level, fields = written(lines)
    assert (level, fields["prepared"], fields["unprepared"], fields["failed"]) == ("WARNING", "0", "1", "1")
    assert fields["error"] == "OperationalError:-"


def test_one_read_prepares_a_replacement_connection(
    fleet: Fleet, lane: HubPool, lines: pytest.LogCaptureFixture, migrated_db: HubDatabase
) -> None:
    """The pool opens a connection in place of a broken one while the hub serves: it lends it unprepared, nothing is
    read for it, and the other nine stay prepared. The first read of the state on it leaves all of its statements
    prepared, and it keeps as many of them as the others."""
    device = connected(fleet)
    prepare(lane, fleet.hub.config, fleet.hub.clock)
    before = lane_plans(lane)
    assert all(len(found) > STATEMENTS for found in before.values())
    with lane.lane(10) as connections:
        gone = connections[0].info.backend_pid
        with migrated_db.admin() as admin:  # the server ends it while it is lent: the pool opens another one
            admin.execute("SELECT pg_terminate_backend(%s, 10000)", (gone,))
        with pytest.raises(psycopg.OperationalError):
            connections[0].execute("SELECT 1")
    lane.wait(timeout=30)
    after = lane_plans(lane)
    assert len(after) == DEVICE_POOL_MAX
    [new] = set(after) - set(before)
    assert set(before) - set(after) == {gone}
    assert after[new] == {}
    assert all(len(after[pid]) > STATEMENTS for pid in after if pid != new)
    assert written(lines)[1]["prepared"] == str(DEVICE_POOL_MAX)  # one line, from the start
    with lane.lane(10) as connections:
        by_backend = {connection.info.backend_pid: connection for connection in connections}
        state_read(fleet, device, by_backend[new])
        expected = set(planned(next(connection for pid, connection in by_backend.items() if pid != new)))
        only_counted(planned(by_backend[new]), expected)
        assert {connection.prepared_max for connection in connections} == {500}
        lent_as_before(by_backend[new])


# --- failures --------------------------------------------------------------------------------------------------------


def test_a_failure_is_counted_and_the_connections_are_lent(
    fleet: Fleet, lane: HubPool, lines: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The line names the class and the SQLSTATE of the first error, never its message, which can hold a value."""
    connected(fleet)

    def fails(connection: psycopg.Connection[Any], *_args: Any, **_kwargs: Any) -> None:
        connection.execute("SELECT 'a value of a row'::integer")

    monkeypatch.setattr(state, "active_state", fails)
    prepare(lane, fleet.hub.config, fleet.hub.clock)
    level, fields = written(lines)
    count = str(DEVICE_POOL_MAX)
    assert (level, fields["prepared"], fields["unprepared"], fields["failed"]) == ("WARNING", "0", count, count)
    assert fields["error"] == "InvalidTextRepresentation:22P02"
    with lane.lane(10) as connections:
        assert len(connections) == DEVICE_POOL_MAX
        for connection in connections:
            lent_as_before(connection)


def test_a_locked_table_never_holds_the_start(fleet: Fleet, lane: HubPool, migrated_db: HubDatabase) -> None:
    """Behind an `ACCESS EXCLUSIVE` lock the preparation of a connection ends after `LOCK_TIMEOUT`."""
    connected(fleet)
    with psycopg.connect(migrated_db.owner_url) as holder:
        holder.execute("LOCK TABLE hub.device_stream IN ACCESS EXCLUSIVE MODE")
        done = prepare(lane, fleet.hub.config, fleet.hub.clock)
        holder.rollback()
    assert (done.prepared, done.failed, done.error) == (0, DEVICE_POOL_MAX, "LockNotAvailable:55P03")


def test_a_connection_that_breaks_is_counted_and_replaced(
    fleet: Fleet, lane: HubPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    connected(fleet)
    read = state.active_state
    broken: list[int] = []

    def breaks(connection: psycopg.Connection[Any], *args: Any, **kwargs: Any) -> Any:
        if not broken:
            broken.append(connection.info.backend_pid)
            connection.close()
            raise psycopg.OperationalError("the connection is lost")
        return read(connection, *args, **kwargs)

    monkeypatch.setattr(state, "active_state", breaks)
    done = prepare(lane, fleet.hub.config, fleet.hub.clock)
    assert (done.prepared, done.failed, done.error) == (DEVICE_POOL_MAX - 1, 1, "OperationalError:-")
    lane.wait(timeout=30)
    after = lane_plans(lane)
    assert len(after) == DEVICE_POOL_MAX
    assert broken[0] not in after


def test_a_closed_pool_never_stops_the_start(fleet: Fleet, lane: HubPool) -> None:
    lane.close()
    done = prepare(lane, fleet.hub.config, fleet.hub.clock)
    assert (done.prepared, done.unprepared, done.error) == (0, DEVICE_POOL_MAX, "PoolClosed:-")
    assert done.warns


# --- what is read ----------------------------------------------------------------------------------------------------


def test_one_active_device_of_each_kind_is_read(fleet: Fleet) -> None:
    first, _ = fleet.platform_device()
    second, _ = fleet.platform_device()
    never, _ = fleet.platform_device()
    decertified, _ = fleet.platform_device()
    own = fleet.org_device(fleet.world.public_org(), {})
    for device in (first, second, decertified, own):
        seen(fleet, device)
    fleet.execute("UPDATE hub.device SET state = 'decertified' WHERE id = %s", decertified.id)
    found = {str(kind): str(device) for device, kind in fleet.rows(DEVICES)}
    assert set(found) == {"platform", "org"}
    assert found["org"] == own.id
    assert found["platform"] in {first.id, second.id}
    assert never.id not in found.values()


def test_a_hub_without_a_device_has_nothing_to_read(
    fleet: Fleet, lane: HubPool, lines: pytest.LogCaptureFixture
) -> None:
    """A new hub: its connections stay unprepared, which is no warning."""
    prepare(lane, fleet.hub.config, fleet.hub.clock)
    level, fields = written(lines)
    assert (level, fields["prepared"], fields["unprepared"]) == ("INFO", "0", str(DEVICE_POOL_MAX))
    assert (fields["failed"], fields["devices"]) == ("0", "0")


# --- the asynchronous library and the logger -------------------------------------------------------------------------

LOADED = """
    import asyncio, os, sys
    from agent_hub.app import create_app
    from agent_hub.config import load_config

    BACKEND = "anyio._backends._asyncio"
    app = create_app(load_config(os.environ), jobs=[], run_jobs=False)

    async def start():
        before = BACKEND in sys.modules
        async with app.router.lifespan_context(app):
            print("loaded", before, BACKEND in sys.modules)

    asyncio.run(start())
"""
"""The start of the app in a process of its own, as uvicorn runs it: the test client of this process loads the backend
by itself."""


def test_the_backend_of_the_asynchronous_library_is_loaded_at_the_start(migrated_db: HubDatabase) -> None:
    environ = {"PYTHONPATH": ":".join(sys.path), **hub_environ(migrated_db)}
    run = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(LOADED)],
        env=environ,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.splitlines()[-1] == "loaded False True", run.stdout + run.stderr


def test_the_logger_of_the_line_is_registered() -> None:
    assert rehearsal.LOGGER == "agent_hub.device_connections"
    settings = cli.log_config()
    assert settings["loggers"][rehearsal.LOGGER] == {"handlers": ["default"], "level": "INFO", "propagate": False}
