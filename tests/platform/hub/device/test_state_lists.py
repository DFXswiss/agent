"""U-HUB-device-api (state, ADR-1191, V1 of the hub call inventory): the lists of `GET /v1/device/state` that have no
rows are counted in one statement (`agent_hub.db.kept.foresee`) and take no round trip of their own; the answer is the
one the lists' own queries give. What every device reads goes out beside that count. Red on develop c8976533: a device
without work sent every one of these queries, one after the other."""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.central.store import HANDOVER
from agent_hub.db import kept
from agent_hub.db.kept import Read
from agent_hub.device import state
from agent_hub.device.features import RUN_PLACED, WORK_PLACED
from agent_hub.device.routes import STATE_SNAPSHOT
from agent_hub.http import timing
from agent_runner.sync import ws
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.device.test_platform_join import join_entry, offered, post
from tests.platform.hub.device.varied_state import Varied
from tests.platform.hub.orgs.support import World

Connection = psycopg.Connection[Any]


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The texts of the statements the test's own thread sends through the hub's cursors (a request before may have left
    work to another thread)."""
    found: list[str] = []
    own = threading.get_ident()
    execute = timing.TimedCursor.execute

    def noted(self: Any, query: Any, params: Any = None, **options: Any) -> Any:
        if threading.get_ident() == own:
            found.append(timing.query_text(query))
        return execute(self, query, params, **options)

    monkeypatch.setattr(timing.TimedCursor, "execute", noted)
    return found


def answer(connection: Connection, hub: Any, device: str, kind: str, now: datetime) -> dict[str, Any]:
    connection.execute(STATE_SNAPSHOT, prepare=False)
    found = state.active_state(connection, UUID(device), hub.config, now, device_kind=kind)
    connection.rollback()  # the next answer starts from the same rows
    return found


def test_a_list_counts_as_empty_only_for_its_own_query_and_values(migrated_db: HubDatabase) -> None:
    """By position, by name and with an escaped percent sign; a list with rows gives them; other values, another
    connection and a read outside the snapshot are sent."""
    numbers = "SELECT n FROM generate_series(1, %s) n WHERE n > %s ORDER BY n"
    named = "SELECT n %% 2 FROM generate_series(1, %(top)s) n WHERE n > %(low)s AND %(top)s::int > 0 ORDER BY n"
    empty, full = Read(numbers, (3, 3)), Read(numbers, (3, 1))
    empty_named, full_named = Read(named, {"top": 2, "low": 2}), Read(named, {"top": 2, "low": 0, "unused": None})
    reads = [empty, full, empty_named, full_named]
    with psycopg.connect(migrated_db.writer_url) as connection, psycopg.connect(migrated_db.writer_url) as other:
        asked: list[str] = []

        class Noting:
            def execute(self, query: Any, params: Any = None) -> Any:
                asked.append(str(query))
                return connection.execute(query, params)

            def pipeline(self) -> Any:
                return connection.pipeline()

        noting = Noting()
        kept.foresee(noting, reads)
        assert asked == []  # nothing keeps the count outside a snapshot
        with kept.snapshot(noting):
            kept.foresee(noting, [])
            kept.foresee(other, reads)
            assert asked == []
            kept.foresee(noting, reads)
            assert asked[1:] == [numbers, named]  # those with rows follow the count together
            assert [kept.rows(noting, read) for read in (empty, empty_named)] == [[], []]
            assert kept.rows(noting, Read(numbers, (3, 3))) == []
            assert kept.rows(noting, full) == [(2,), (3,)]
            assert kept.rows(noting, full_named) == [(1,), (0,)]
            assert len(asked) == 3
            assert kept.rows(noting, Read(numbers, (4, 3))) == [(4,)]
            assert len(asked) == 4
            assert kept.rows(other, empty) == []
            assert len(asked) == 4
            with kept.every_list():
                assert kept.rows(noting, empty) == []
            assert asked[4:] == [numbers]
            assert kept.rows(noting, empty) == []
            assert len(asked) == 5
        assert kept.rows(noting, empty) == []
        assert len(asked) == 6


def test_reads_sent_ahead_answer_with_their_own_rows(migrated_db: HubDatabase, sent: list[str]) -> None:
    """One pipeline holds the count and every read ahead; each answers from its own rows, by its query and its values,
    as often as it is asked and with a list of its own; every other read is sent."""
    numbers, letters = "SELECT n FROM generate_series(1, %s) n ORDER BY n", "SELECT %(a)s::text WHERE %(b)s::boolean"
    ahead = [Read(numbers, (2,)), Read(numbers, (3,)), Read(letters, {"a": "x", "b": True}), Read(numbers, (0,))]
    empty = Read("SELECT 1 WHERE %s::boolean", (False,))
    with timing.TimedConnection.connect(migrated_db.writer_url, cursor_factory=timing.TimedCursor) as connection:
        with kept.snapshot(connection):
            kept.foresee(connection, [empty], ahead)
            assert sent[1:] == [read.query for read in ahead]
            sent.clear()
            for _ in range(2):
                found = [kept.rows(connection, read) for read in (*ahead, empty)]
                assert found == [[(1,), (2,)], [(1,), (2,), (3,)], [("x",)], [], []]
                found[0].clear()  # the caller's own list
            with kept.every_list():
                assert kept.rows(connection, ahead[0]) == [(1,), (2,)]
            assert sent == []
            assert kept.rows(connection, Read(numbers, (1,))) == [(1,)]
            assert sent == [numbers]
        assert kept.rows(connection, ahead[0]) == [(1,), (2,)]
        assert sent == [numbers] * 2


def test_the_state_is_the_one_every_read_would_give(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """For every device of the scene that holds each kind of record: the same answer with what is read ahead and with
    every query sent by its provider. One of its Mac bookings passed: the state read closes it and leaves it out, also
    when its rows were read ahead."""
    varied = Varied(world)
    varied.grow(4)
    hub = varied.world.hub
    bookings = {}
    for name, device in varied.devices.items():
        kind = "org" if name == "device of one organization" else "platform"
        now = hub.clock()
        with varied.connection() as connection:
            short = answer(connection, hub, device.id, kind, now)
            with monkeypatch.context() as alone:
                alone.setattr(kept, "foresee", lambda *_reads: None)  # every read is sent where its provider asks
                assert answer(connection, hub, device.id, kind, now) == short, name
            bookings[name] = {booking["booking_id"] for booking in short["mac_bookings"]}
            live = "SELECT id FROM hub.mac_booking WHERE device_id = %s AND state = 'active' AND ends_at > %s"
            assert bookings[name] == {str(row[0]) for row in connection.execute(live, (device.id, now))}
            passed = "SELECT count(*) FROM hub.mac_booking WHERE state = 'active' AND ends_at <= %s"
            assert connection.execute(passed, (now,)).fetchone()[0] == 1
    assert len([name for name, found in bookings.items() if found]) == 1


def test_a_device_without_work_waits_for_the_database_twice(
    fleet: Fleet, sent: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every list the areas name is counted in one statement and none of those without rows is sent; what the areas read
    for every device goes out beside that count, and no provider sends a statement of its own. Every named read is read
    with exactly the query and the values its area named: with all lists sent, each named query is among them. The
    device announced what the runner of this release does and belongs to an organization, so every section has its
    field."""
    device, _ = fleet.platform_device()
    features = [*ws.FEATURES, RUN_PLACED, WORK_PLACED, HANDOVER]
    fleet.execute("UPDATE hub.device SET features = %s WHERE id = %s", features, device.id)
    fleet.world.private_org()
    for item in offered(fleet, device):
        assert post(fleet, device, item["org_id"], join_entry(fleet.world, device, item)).status_code == 200
    hub = fleet.hub
    calls: list[tuple[list[Read], list[Read]]] = []
    foresee = kept.foresee

    def noted(connection: Any, lists: Any, ahead: Any = ()) -> None:
        calls.append((list(lists), list(ahead)))
        foresee(connection, lists, ahead)

    monkeypatch.setattr(kept, "foresee", noted)
    with hub.pool.connection() as connection:
        now = hub.clock()
        sent.clear()
        found = answer(connection, hub, device.id, "platform", now)
        short = list(sent)
        sent.clear()
        with kept.every_list():
            answer(connection, hub, device.id, "platform", now)
    [(none, first), (lists, second)] = calls[:2]
    assert none == []
    assert found["assigned"]
    assert (found["run_placements"], found["work_placements"], found["central"]["transfers"]) == ([], [], [])
    queries = {read.query for read in lists}
    assert len(queries) >= 15
    assert queries <= set(sent)
    assert queries & set(short) == set()
    begin, *others = short
    assert begin == STATE_SNAPSHOT
    [counting] = [text for text in others if text.startswith("SELECT (SELECT count(*) FROM (")]
    assert others == [*(read.query for read in first), counting, *(read.query for read in second)]
    assert len(sent) == len(short) + len(queries)
