"""The ends of a stream wait behind no other device call (`agent_hub.stream.backlog`).

On 2026-12-31 most VMs placed on another device failed: the hub sent the tickets of a stream of calls only after each of
its two ends had waited, one after the other, for a thread of the device calls. The first test holds the hub in that
state - every thread of the device calls taken, a heartbeat waiting for one, the audit lock held by another
transaction - and opens, records and opens again a stream of calls on the real hub. The others test the parts alone."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Coroutine, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest
from psycopg import OperationalError
from psycopg.errors import LockNotAvailable

from agent_hub.audit.chain import AUDIT_LOCK, AuditHeld, AuditRow
from agent_hub.http import timing
from agent_hub.runplace import store
from agent_hub.scheduler.core import LOAD_FRESH_SECONDS
from agent_hub.stream import backlog, presence, service
from agent_hub.stream.backlog import Asked, Backlog, Rows
from agent_hub.stream.service import EndAsked, StreamService
from agent_hub.stream.ws import BEATS, INTERNAL, DeviceSocket
from agent_hub.workplace import stream as workstream
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.stream.support import CAPACITY, LiveHub, wait_for
from tests.platform.hub.stream.test_run_relay import _device, _settled, relay
from tests.platform.hub.stream.test_run_stream import _send
from tests.platform.hub.stream.test_work_call_stream import (
    PHASE,
    _audited,
    _closed_code,
    _next,
    _running,
    fleet,
    scene,
    switches,
)

__all__ = ["fleet", "relay", "scene", "switches"]


def _executor(live: LiveHub) -> timing.TimedExecutor:
    """The executor of the served hub's loop: the one that takes a piece of work handed over there."""
    found: list[timing.TimedExecutor] = []
    submit = timing.TimedExecutor.submit

    def seen(self: timing.TimedExecutor, *args: Any, **named: Any) -> Any:
        found.append(self)
        return submit(self, *args, **named)

    assert live.service.loop is not None
    with patch.object(timing.TimedExecutor, "submit", seen):
        asyncio.run_coroutine_threadsafe(asyncio.to_thread(int), live.service.loop).result(10)
    return found[0]


@contextmanager
def _device_threads_taken(live: LiveHub) -> Iterator[timing.TimedExecutor]:
    """Every thread of the device lane is held, as by slow device calls."""
    executor = _executor(live)
    release = threading.Event()
    token = timing.CURRENT.set(timing.Owner("POST", "/v1/device/work-placements/report"))
    try:
        for _ in range(executor.device_workers):
            executor.submit(release.wait, 60)
    finally:
        timing.CURRENT.reset(token)
    try:
        assert wait_for(lambda: executor.device_busy == executor.device_workers)
        yield executor
    finally:
        release.set()


@contextmanager
def _audit_lock_held(hub: HubHarness) -> Iterator[None]:
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        yield


def _beat(sessions: list[dict[str, str]] | None = [], **load: int) -> str:  # noqa: B006 - never changed
    return json.dumps({"type": "heartbeat", "capacity": CAPACITY | load, "sessions": sessions, "vms": []})


def test_both_ends_get_their_tickets_while_the_device_calls_and_the_audit_lock_are_taken(
    hub: HubHarness, live: LiveHub, scene: Moves, relay: Any
) -> None:
    placement = _running(scene)
    source, target = _device(live, scene, scene.short), _device(live, scene, scene.room)
    for socket in (source, target):
        _settled(live, socket, placement)  # the hub reads the socket: what follows its connection is done
    with _device_threads_taken(live) as executor, _audit_lock_held(hub):
        for socket in (source, target):
            socket.send(_beat())
        assert wait_for(lambda: executor.device_queued == 2)  # both heartbeats wait, and hold up no later frame
        for _ in range(2):  # the second stream opens while the rows of the first one wait for the lock
            _send(source, "run.open", placement, "source", phase=PHASE)
            assert _next(target, workstream.HINT)["placement_id"] == placement
            _send(target, "run.open", placement, "target", phase=PHASE)
            assert _next(source, "run.")["type"] == _next(target, "run.")["type"] == "run.relay"
            _send(source, "run.began", placement, "source", phase=PHASE)
            _send(source, "run.ended", placement, "source", phase=PHASE, reason="source_left", seconds=1, bytes=6)
        assert wait_for(lambda: len(live.service._rows._rows) == 4)
        assert executor.device_queued == 2
    assert [row[0] for row in _audited(scene, placement, 4)] == ["run_stream.connect", "run_stream.close"] * 2
    assert wait_for(lambda: executor.device_queued == executor.device_busy == 0)


def test_the_rows_get_their_turn_while_the_audit_lock_is_never_free(
    hub: HubHarness, live: LiveHub, scene: Moves, relay: Any
) -> None:
    """In production the lock was held in every sample, with writers queued behind it. Here two of them take it in turn
    for 150 ms each: whoever joins the queue waits longer than 80 ms and less than 320 ms."""
    placement = _running(scene)
    source, target = _device(live, scene, scene.short), _device(live, scene, scene.room)
    ended = threading.Event()
    turns: list[int] = []

    def writer() -> None:
        while not ended.is_set():
            with _audit_lock_held(hub):
                turns.append(threading.get_ident())
                time.sleep(0.15)

    writers = [threading.Thread(target=writer) for _ in range(2)]
    for thread in writers:
        thread.start()
    try:
        for socket, role in ((source, "source"), (target, "target")):
            _send(socket, "run.open", placement, role, phase=PHASE)
            assert _next(socket, "run.")["type"] == "run.relay"
        assert wait_for(lambda: len(set(turns)) == 2)  # both take turns, so one of them always waits for the lock
        _send(source, "run.began", placement, "source", phase=PHASE)
        assert [row[0] for row in _audited(scene, placement, 1)] == ["run_stream.connect"]
    finally:
        ended.set()
        for thread in writers:
            thread.join(10)


def test_an_admission_that_fails_ends_the_socket_as_an_internal_failure(
    live: LiveHub, scene: Moves, relay: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    placement = _running(scene)
    source = _device(live, scene, scene.short)

    def broken(*_args: Any, **_named: Any) -> None:
        raise RuntimeError("the database is away")

    monkeypatch.setattr(workstream, "admitted", broken)
    _send(source, "run.open", placement, "source", phase=PHASE)
    assert _closed_code(source) == 1011


def test_a_removed_device_gets_no_ticket_while_the_heartbeat_that_finds_it_waits(
    live: LiveHub, scene: Moves, relay: Any
) -> None:
    placement = _running(scene)
    source = _device(live, scene, scene.short)
    _settled(live, source, placement)
    with _device_threads_taken(live) as executor:
        scene.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", scene.short.id)
        source.send(_beat())
        assert wait_for(lambda: executor.device_queued == 1)
        for kind in ("run.open", "run.renew"):
            _send(source, kind, placement, "source", phase=PHASE)
            assert (_next(source, "run.")["type"], executor.device_queued) == ("run.closed", 1)
    assert _closed_code(source) == 1008


def test_each_end_of_a_round_gets_its_own_answer(live: LiveHub, scene: Moves) -> None:
    placement = uuid.UUID(_running(scene))
    source, target = uuid.UUID(scene.short.id), uuid.UUID(scene.room.id)
    ends = [
        EndAsked(source, placement, PHASE, "source", False),
        EndAsked(source, placement, PHASE, "target", False),  # not its role
        EndAsked(source, placement, "workspace", "source", False),  # no run of that ID
        EndAsked(uuid.uuid4(), placement, PHASE, "source", False),  # no device
        EndAsked(target, placement, PHASE, "target", True),
    ]
    assert live.service._judged(ends) == [target, None, None, None, source]
    scene.desk.execute("UPDATE hub.principal SET disabled_at = now() WHERE id = %s", scene.short.id)
    assert live.service._judged(ends) == [None, None, None, None, source]


def test_a_heartbeat_that_waits_keeps_its_time_and_what_its_own_frame_named(
    hub: HubHarness, live: LiveHub, scene: Moves, relay: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    placement = _running(scene)
    source = _device(live, scene, scene.short)
    _settled(live, source, placement)
    found: list[tuple[datetime, Any]] = []
    real = presence.heartbeat

    def seen(*args: Any, **named: Any) -> presence.Heartbeat:
        found.append((named["now"], named["states"]))
        return real(*args, **named)

    monkeypatch.setattr(presence, "heartbeat", seen)
    session = "0193000c-0000-7000-8000-0000000000a1"
    sent: list[datetime] = []
    with _device_threads_taken(live):
        for sessions in ([{"session_id": session, "state": "working"}], [], None):
            sent.append(hub.clock())
            source.send(_beat(sessions))
            _settled(live, source, placement)  # the hub read the heartbeat
            hub.clock.advance(3)
        assert found == []
    assert wait_for(lambda: len(found) == 3)
    assert found == list(zip(sent, [{session: "working"}, {}, None], strict=True))


def _two_measured(hub: HubHarness, live: LiveHub, socket: Any, placement: str) -> list[datetime]:
    """Two heartbeats with a measurement which the hub read, the second one when the score of the first is stale."""
    sent: list[datetime] = []
    for load in (11, 12):
        hub.clock.advance(LOAD_FRESH_SECONDS + 10)
        sent.append(hub.clock())
        socket.send(_beat(cpu_use_pct=load, memory_use_pct=load))
        _settled(live, socket, placement)
    return sent


def _measured(scene: Moves, sent: list[datetime]) -> list[tuple[Any, ...]]:
    return scene.desk.rows(
        "SELECT measured_at, cpu_use_pct FROM hub.device_load WHERE device_id = %s AND measured_at = ANY(%s)"
        " ORDER BY measured_at",
        scene.short.id,
        sent,
    )


def test_a_socket_that_ends_waits_for_none_of_its_heartbeats_and_keeps_their_measurements(
    hub: HubHarness, live: LiveHub, scene: Moves, relay: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first heartbeat stands before the end of the connection in the device lane, the second one behind it. The
    second makes the score of the device fresh again, which is announced also after the end; the first is stale itself
    when it is recorded. Neither counts as a sign of the device once more then. Neither changes the capacity either,
    which would be announced as well, but only by a heartbeat recorded before the end, and the two race."""
    placement = _running(scene)
    source, device = _device(live, scene, scene.short), uuid.UUID(scene.short.id)
    announced: list[uuid.UUID] = []
    signs: list[datetime] = []
    monkeypatch.setattr(presence, "announce_capacity", announced.append)
    source.send(_beat())
    assert wait_for(lambda: announced == [device])  # follows the commit of the capacity
    announced.clear()
    _settled(live, source, placement)
    real = store.served

    def sign(now: datetime) -> datetime:
        signs.append(now)
        return real(now)

    monkeypatch.setattr(store, "served", sign)
    with _device_threads_taken(live) as executor:
        sent = _two_measured(hub, live, source, placement)
        assert signs == [sent[0], sent[0], sent[1], sent[1]]  # each heartbeat, and the frame that settles it
        source.close()
        assert wait_for(lambda: device not in live.service.devices)
        assert executor.device_queued == 2  # the first heartbeat and the end of the connection
        hub.clock.advance(3)
    assert wait_for(lambda: len(_measured(scene, sent)) == 2)
    assert _measured(scene, sent) == [(sent[0], 11), (sent[1], 12)]
    [(ended,)] = scene.desk.rows(
        "SELECT disconnected_at IS NOT NULL FROM hub.device_presence WHERE device_id = %s", scene.short.id
    )
    assert ended
    assert wait_for(lambda: live.service._beats == set())
    assert announced == [device]
    assert len(signs) == 4


def test_a_socket_that_fails_keeps_the_measurements_of_its_waiting_heartbeats(
    hub: HubHarness, live: LiveHub, scene: Moves, relay: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    placement = _running(scene)
    source = _device(live, scene, scene.short)
    _settled(live, source, placement)

    def broken(*_args: Any, **_named: Any) -> None:
        raise RuntimeError("the database is away")

    with _device_threads_taken(live):
        sent = _two_measured(hub, live, source, placement)
        monkeypatch.setattr(workstream, "admitted", broken)
        _send(source, "run.open", placement, "source", phase=PHASE)
        assert _closed_code(source) == INTERNAL
    assert wait_for(lambda: len(_measured(scene, sent)) == 2)


def test_a_late_measurement_tells_once_that_the_score_is_fresh_again(
    hub: HubHarness, live: LiveHub, scene: Moves
) -> None:
    device = uuid.UUID(scene.short.id)
    _device(live, scene, scene.short)
    capacity = CAPACITY | {"cpu_use_pct": 11, "memory_use_pct": 11}
    found: list[presence.Heartbeat] = []
    for seconds in (LOAD_FRESH_SECONDS + 10, 3):
        hub.clock.advance(seconds)
        with hub.pool.connection() as connection, connection.transaction():
            found.append(
                presence.heartbeat(
                    connection,
                    device,
                    instance=live.service.instance,
                    connected_at=datetime(2020, 1, 1, tzinfo=UTC),  # a connection a newer one took the place of
                    now=hub.clock(),
                    capacity=capacity,
                )
            )
    assert found == [
        presence.Heartbeat(current=False, capacity_changed=True),
        presence.Heartbeat(current=False, capacity_changed=False),
    ]


@pytest.mark.parametrize("current", [True, False], ids=["connected", "ended"])
@pytest.mark.parametrize(
    ("waited", "told"),
    [
        (5, False),  # the score of before is still fresh
        (15, True),  # it expired while the heartbeat waited
        (LOAD_FRESH_SECONDS + 1, False),  # the waiting measurement is stale as well
    ],
)
def test_a_score_that_expires_while_the_next_heartbeat_waits_is_told_as_fresh_again(
    live: LiveHub, scene: Moves, waited: int, told: bool, current: bool
) -> None:
    hub = scene.desk.hub
    device = uuid.UUID(scene.short.id)
    _device(live, scene, scene.short)
    connected_at = live.service.devices[device].connected_at
    capacity = CAPACITY | {"cpu_use_pct": 11, "memory_use_pct": 11}

    def beat(connected: datetime, arrived: datetime) -> presence.Heartbeat:
        with hub.pool.connection() as connection, connection.transaction():
            return presence.heartbeat(
                connection,
                device,
                instance=live.service.instance,
                connected_at=connected,
                now=arrived,
                capacity=capacity,
                clock=hub.clock,
            )

    hub.clock.advance(LOAD_FRESH_SECONDS + 10)
    assert beat(connected_at, hub.clock()).capacity_changed
    hub.clock.advance(20)
    arrived = hub.clock()
    hub.clock.advance(waited)
    found = beat(connected_at if current else datetime(2020, 1, 1, tzinfo=UTC), arrived)
    assert found == presence.Heartbeat(current=current, capacity_changed=told)


def test_a_heartbeat_that_finds_its_device_removed_after_its_socket_ended_ends_the_relayed_streams(
    live: LiveHub, scene: Moves, relay: Any
) -> None:
    placement = _running(scene)
    source, target = _device(live, scene, scene.short), _device(live, scene, scene.room)
    for socket, role in ((source, "source"), (target, "target")):
        _send(socket, "run.open", placement, role, phase=PHASE)
        assert _next(socket, "run.")["type"] == "run.relay"
    with _device_threads_taken(live) as executor:
        source.send(_beat())
        assert wait_for(lambda: executor.device_queued == 1)  # it has begun
        source.close()
        assert wait_for(lambda: uuid.UUID(scene.short.id) not in live.service.devices)
        scene.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", scene.short.id)
    told = _next(target, "run.")
    assert (told["type"], told["reason"]) == ("run.closed", "not_found")


@pytest.mark.parametrize("ending", ["disconnect", "expire"])
def test_the_end_of_a_connection_locks_the_device_before_its_presence_like_a_heartbeat(
    hub: HubHarness, live: LiveHub, scene: Moves, ending: str
) -> None:
    """A heartbeat holds the device row and takes the presence row next, while the end of the connection waits."""
    device = uuid.UUID(scene.short.id)
    _device(live, scene, scene.short)
    connected_at, instance = live.service.devices[device].connected_at, live.service.instance
    later = hub.clock() + timedelta(hours=1)
    ended: list[Any] = []

    def end() -> None:
        with hub.pool.connection() as connection, connection.transaction():
            if ending == "disconnect":
                ended.append(presence.disconnect(connection, device, instance, connected_at, later))
            else:
                ended.append(device in presence.expire(connection, later, 60))

    thread = threading.Thread(target=end)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT 1 FROM hub.device WHERE id = %s FOR NO KEY UPDATE", (device,))
        thread.start()

        def held_up() -> bool:
            """Another session waits for this one, which holds the device alone (`pg_locks` is read anew each time)."""
            row = connection.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_locks"
                " WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
            ).fetchone()
            return row is not None and bool(row[0])

        assert wait_for(held_up)
        assert ended == []
        connection.execute("SET LOCAL lock_timeout = '500ms'")
        connection.execute(
            "UPDATE hub.device_presence SET worked_at = worked_at WHERE device_id = %s",
            (device,),
        )
    thread.join(10)
    assert ended == [True]


def test_too_many_waiting_rows_hold_up_no_socket_that_wrote_none(
    hub: HubHarness, live: LiveHub, scene: Moves, relay: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backlog, "ROWS_WAITING", 1)
    placement = _running(scene)
    source, target = _device(live, scene, scene.short), _device(live, scene, scene.room)
    _send(source, "run.open", placement, "source", phase=PHASE)
    assert _next(source, "run.")["type"] == "run.relay"
    with _audit_lock_held(hub):
        _send(source, "run.ended", placement, "source", phase=PHASE, reason="source_left", seconds=1, bytes=6)
        assert wait_for(lambda: len(live.service._rows._rows) == 2)
        _send(target, "run.credit", placement, "target", phase=PHASE, n=1)
        _send(target, "run.data", placement, "target", phase=PHASE, data="c2VhbGVk", more=False)
        _send(target, "run.open", placement, "source", phase=PHASE)  # not its role: refused, and no row
        assert _next(target, "run.")["reason"] == "not_found"
        _settled(live, target, placement)
        _send(source, "run.renew", placement, "target")  # its sender is read no further
        with pytest.raises(TimeoutError):
            _next(source, "run.", 0.5)
    assert _next(source, "run.")["reason"] == "not_found"


def test_too_many_waiting_rows_hold_up_a_socket_whose_frame_wrote_one_after_its_wait(
    hub: HubHarness, live: LiveHub, scene: Moves, relay: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report waits for the admission of its end and writes its row after the hub read on."""
    monkeypatch.setattr(backlog, "ROWS_WAITING", 1)
    placement = _running(scene)
    source = _device(live, scene, scene.short)
    _device(live, scene, scene.room)  # the relay is chosen only while the other device knows it
    with _audit_lock_held(hub):
        with _admission_held(monkeypatch) as asked:
            _send(source, "run.open", placement, "source", phase=PHASE)
            assert asked.wait(10)
            _send(source, "run.began", placement, "source", phase=PHASE)
        assert _next(source, "run.")["type"] == "run.relay"
        assert wait_for(lambda: len(live.service._rows._rows) == 1)
        _settled(live, source, placement)  # the next frame is handled, and then the socket waits
        _send(source, "run.renew", placement, "target")
        with pytest.raises(TimeoutError):
            _next(source, "run.", 0.5)
    assert _next(source, "run.")["reason"] == "not_found"


@contextmanager
def _admission_held(monkeypatch: pytest.MonkeyPatch) -> Iterator[threading.Event]:
    """The admission of an end of `calls` that is asked now waits until the block ends; the event tells that it does."""
    asked, go, real = threading.Event(), threading.Event(), workstream.admitted

    def held(*args: Any, **named: Any) -> Any:
        asked.set()
        go.wait(20)
        return real(*args, **named)

    monkeypatch.setattr(workstream, "admitted", held)
    try:
        yield asked
    finally:
        go.set()


def test_what_a_device_reports_of_a_stream_waits_for_the_admission_of_its_end(
    live: LiveHub, scene: Moves, relay: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    placement = _running(scene)
    source = _device(live, scene, scene.short)
    _device(live, scene, scene.room)  # the relay is chosen only while the other device knows it
    waiting: list[Any] = []
    real = Backlog.add

    async def seen(self: Backlog, key: Any, work: Any) -> None:
        await real(self, key, work)
        waiting.append(key)

    monkeypatch.setattr(Backlog, "add", seen)
    with _admission_held(monkeypatch) as asked:
        _send(source, "run.open", placement, "source", phase=PHASE)
        assert asked.wait(10)
        _send(source, "run.began", placement, "source", phase=PHASE)
        _send(source, "run.ended", placement, "source", phase=PHASE, reason="source_left", seconds=1, bytes=6)
        assert wait_for(lambda: waiting == [(placement, PHASE)] * 3)  # the hub read them all
        assert live.service._rows._rows == []
    assert _next(source, "run.")["type"] == "run.relay"
    assert [row[0] for row in _audited(scene, placement, 2)] == ["run_stream.connect", "run_stream.close"]


def test_an_end_whose_socket_leaves_during_its_admission_hints_nobody(
    live: LiveHub, scene: Moves, relay: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    placement = _running(scene)
    source, target = _device(live, scene, scene.short), _device(live, scene, scene.room)
    ending = live.service.devices[uuid.UUID(scene.short.id)]
    with _admission_held(monkeypatch) as asked:
        _send(source, "run.open", placement, "source", phase=PHASE)
        assert asked.wait(10)
        source.close()
        assert wait_for(lambda: ending.close_code is not None)
    assert wait_for(lambda: uuid.UUID(scene.short.id) not in live.service.devices)
    with pytest.raises(TimeoutError):
        _next(target, workstream.HINT, 0.5)


def test_the_end_of_a_stream_is_recorded_when_its_socket_ends_while_too_many_rows_wait(
    hub: HubHarness, live: LiveHub, scene: Moves, relay: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backlog, "ROWS_WAITING", 1)
    placement = _running(scene)
    source, device = _device(live, scene, scene.short), uuid.UUID(scene.short.id)
    _device(live, scene, scene.room)  # the relay is chosen only while the other device knows it
    _send(source, "run.open", placement, "source", phase=PHASE)
    assert _next(source, "run.")["type"] == "run.relay"
    with _audit_lock_held(hub):
        _send(source, "run.ended", placement, "source", phase=PHASE, reason="source_left", seconds=1, bytes=6)
        assert wait_for(lambda: live.service._rows._rows != [])
        assert live.service.loop is not None
        live.service.loop.call_soon_threadsafe(live.service.devices[device].close, INTERNAL)
        assert _closed_code(source) == INTERNAL
    # the beginning, whose report never came, and the end
    assert [row[0] for row in _audited(scene, placement, 2)] == ["run_stream.connect", "run_stream.close"]


# -- the parts --------------------------------------------------------------------------------------------------------


def _run(body: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(asyncio.wait_for(body(), 20))


def _unexpected(error: BaseException) -> None:
    raise AssertionError("no work fails here") from error


def test_the_work_of_one_key_keeps_its_order_and_holds_up_no_other() -> None:
    async def body() -> None:
        done: list[str] = []
        go = asyncio.Event()

        async def slow() -> None:
            await go.wait()
            done.append("a1")

        async def quick(name: str) -> None:
            done.append(name)

        work = Backlog(_unexpected)
        await work.add("a", slow)
        await work.add("a", lambda: quick("a2"))
        await work.add("b", lambda: quick("b1"))
        await work.settled("b")
        assert (done, work.waits("a"), work.waits("b")) == (["b1"], True, False)
        go.set()
        await work.settled("a")
        await work.drained()
        assert done == ["b1", "a1", "a2"]

    _run(body)


def test_the_first_failure_is_told_once_and_nothing_begins_after_it() -> None:
    async def body() -> None:
        told: list[str] = []
        begun: list[str] = []

        async def fails(name: str) -> None:
            begun.append(name)
            raise ValueError(name)

        work = Backlog(lambda error: told.append(str(error)))
        for name in ("first", "second"):
            await work.add("a", partial(fails, name))
        await work.broken
        await work.drained()
        assert (told, begun) == (["first"], ["first"])

    _run(body)


def test_the_kept_work_goes_on_after_a_failure_and_its_own_failure_is_in_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def body() -> None:
        told: list[str] = []
        begun: list[str] = []

        async def fails(name: str) -> None:
            begun.append(name)
            raise ValueError(name)

        work = Backlog(lambda error: told.append(str(error)), kept="a")
        for key, name in (("b", "b1"), ("b", "b2"), ("a", "a1"), ("a", "a2")):
            await work.add(key, partial(fails, name))
        await work.drained()
        assert (told, begun) == (["b1"], ["b1", "a1", "a2"])

    _run(body)
    assert [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING] == [
        "work of a device socket (a) failed after its first failure"
    ] * 2


@pytest.mark.parametrize("late", [False, True])
def test_a_stop_of_the_hub_waits_for_the_heartbeats_of_ended_sockets_and_names_those_left(
    late: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(service, "FLUSH_SECONDS", 0.3)

    async def body() -> None:
        done: list[int] = []
        gates = [asyncio.Event(), asyncio.Event()]
        beats: set[asyncio.Task[None]] = set()

        async def beat(number: int) -> None:
            await gates[number].wait()
            done.append(number)

        for number in (0, 1):
            work = Backlog(_unexpected, kept=BEATS)
            await work.add(BEATS, partial(beat, number))
            service.go_on(beats, work)
        for gate in gates[:1] if late else gates:
            asyncio.get_running_loop().call_later(0.05, gate.set)
        hub = SimpleNamespace(
            close_all=lambda: None,
            context=SimpleNamespace(clock=lambda: datetime.now(UTC)),
            instance="instance",
            _beats=beats,
            _renewer=None,
            _rows=Rows("live.audit", lambda _rows, _wait_ms: None),
            _tasks=set(),
            _transaction=lambda *_args: None,
        )
        await StreamService.end_channels(cast(Any, hub))
        assert done == ([0] if late else [0, 1])
        gates[1].set()
        await asyncio.gather(*beats)

    _run(body)
    named = [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]
    assert named == (["live service: the last heartbeats of 1 sockets are not recorded"] if late else [])


def test_a_socket_with_too_much_open_work_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backlog, "WORK_PER_SOCKET", 2)

    async def body() -> None:
        go = asyncio.Event()
        done: list[str] = []

        async def wait(name: str) -> None:
            await go.wait()
            done.append(name)

        work = Backlog(_unexpected)
        for key in ("a", "b"):
            await work.add(key, partial(wait, key))
        waiting = [asyncio.ensure_future(work.add(key, partial(wait, key))) for key in ("c", "d")]
        await asyncio.sleep(0.05)
        assert not any(task.done() for task in waiting)
        waiting[1].cancel()  # its work is handed over all the same
        go.set()
        await waiting[0]
        await work.drained()
        assert sorted(done) == ["a", "b", "c", "d"]

    _run(body)


def test_the_end_may_leave_out_the_work_of_one_key_which_goes_on() -> None:
    async def body() -> None:
        done: list[str] = []
        gates = {"a": asyncio.Event(), "b": asyncio.Event()}

        async def wait(key: str, name: str) -> None:
            await gates[key].wait()
            done.append(name)

        work = Backlog(_unexpected)
        for key, name in (("a", "a1"), ("a", "a2"), ("b", "b1")):
            await work.add(key, partial(wait, key, name))
        ended = asyncio.ensure_future(work.drained(without="a"))
        await asyncio.sleep(0.05)
        assert not ended.done()
        gates["b"].set()
        await ended
        assert done == ["b1"]
        gates["a"].set()
        await work.drained()
        assert done == ["b1", "a1", "a2"]

    _run(body)


def test_questions_that_wait_are_answered_together_and_a_failure_is_that_of_its_question() -> None:
    async def body() -> None:
        rounds: list[list[int]] = []
        go = threading.Event()

        def answer(questions: Sequence[int]) -> list[int]:
            rounds.append(list(questions))
            go.wait(10)
            if 13 in questions:
                raise RuntimeError("away")
            return [2 * question for question in questions]

        asked = Asked("live.ends", answer)
        first = asyncio.ensure_future(asked.ask(1))
        await asyncio.sleep(0.05)
        later = [asyncio.ensure_future(asked.ask(number)) for number in (2, 3, 4)]
        await asyncio.sleep(0.05)
        later[1].cancel()  # its asker is gone
        go.set()
        assert await first == 2
        await asyncio.wait(later)
        assert (later[0].result(), later[1].cancelled(), later[2].result()) == (4, True, 8)
        assert rounds == [[1], [2, 3, 4]]
        failed = await asyncio.gather(*(asked.ask(number) for number in (13, 13, 14)), return_exceptions=True)
        assert [str(answer) for answer in failed] == ["away", "away", "28"]
        assert rounds[2:] == [[13, 13, 14], [13], [13], [14]]
        assert await asked.ask(5) == 10

    _run(body)


def test_a_question_whose_asker_is_gone_after_a_failed_round_harms_no_other() -> None:
    async def body() -> None:
        rounds: list[list[int]] = []
        asking: dict[int, asyncio.Future[int]] = {}
        loop = asyncio.get_running_loop()

        def leaves(number: int) -> None:
            left = threading.Event()
            loop.call_soon_threadsafe(lambda: (asking[number].cancel(), loop.call_soon(left.set)))
            left.wait(10)

        def answer(questions: Sequence[int]) -> list[int]:
            rounds.append(list(questions))
            if len(questions) > 1:
                leaves(1)  # before its turn
                raise RuntimeError("one of them")
            if questions[0] in (2, 3):
                leaves(questions[0])  # while it is answered, and while it fails
            if questions[0] == 3:
                raise RuntimeError("its own")
            return [2 * question for question in questions]

        asked = Asked("live.ends", answer)
        asking.update({number: asyncio.ensure_future(asked.ask(number)) for number in range(1, 5)})
        await asyncio.wait(asking.values())
        assert rounds == [[1, 2, 3, 4], [2], [3], [4]]
        assert [asking[number].cancelled() for number in range(1, 5)] == [True, True, True, False]
        assert asking[4].result() == 8

    _run(body)


def test_a_database_that_is_away_is_not_asked_for_every_question() -> None:
    async def body() -> None:
        rounds: list[list[int]] = []

        def answer(questions: Sequence[int]) -> list[int]:
            rounds.append(list(questions))
            raise OperationalError("away")

        asked = Asked("live.ends", answer)
        failed = await asyncio.gather(*(asked.ask(number) for number in range(4)), return_exceptions=True)
        assert [str(error) for error in failed] == ["away"] * 4
        assert rounds == [[0, 1, 2, 3], [0], [1]]

    _run(body)


def test_a_round_that_fails_once_is_answered_all_the_same() -> None:
    async def body() -> None:
        failures = [RuntimeError("the connection broke")]

        def answer(questions: Sequence[int]) -> list[int]:
            if failures:
                raise failures.pop()
            return [2 * question for question in questions]

        asked = Asked("live.ends", answer)
        one, two = await asyncio.gather(asked.ask(1), asked.ask(2))
        assert (one, two) == (2, 4)

    _run(body)


def test_of_the_heartbeats_that_wait_when_their_socket_ends_only_a_measurement_is_recorded() -> None:
    async def body() -> None:
        begun: list[int] = []
        go = asyncio.Event()
        socket = DeviceSocket(uuid.uuid4(), cast(Any, None), datetime.now(UTC))

        async def on_heartbeat(capacity: dict[str, int], *_rest: Any) -> bool:
            begun.append(capacity["beat"])
            await go.wait()
            return True

        work = Backlog(_unexpected)
        load = {"cpu_use_pct": 1, "memory_use_pct": 1}
        for capacity in ({"beat": 1}, {"beat": 2}, {"beat": 3} | load):
            await work.add("heartbeat", partial(socket._beat, on_heartbeat, capacity, {}, socket.clock()))
        await asyncio.sleep(0.05)
        socket.close(INTERNAL)
        go.set()
        await work.drained()
        assert begun == [1, 3]

    _run(body)


def _row(number: int) -> AuditRow:
    return AuditRow(datetime.now(UTC), "device", "run_stream.connect", "ok", uuid.uuid4(), target_id=str(number))


def test_rows_are_kept_in_their_order_until_they_are_written(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(backlog, "HELD_SECONDS", 0.01)
    monkeypatch.setattr(backlog, "RETRY_SECONDS", 0.01)
    monkeypatch.setattr(backlog, "ROWS_WAITING", 3)
    monkeypatch.setattr(backlog, "WAITS_MS", (80, 80, 160, 320))  # four refusals reach and repeat the last
    waits: list[int] = []

    async def body() -> None:
        failures: list[Exception] = [AuditHeld(), RuntimeError("away"), LockNotAvailable(), AuditHeld(), AuditHeld()]
        written: list[str | None] = []

        def write(rows: Sequence[AuditRow], wait_ms: int) -> None:
            waits.append(wait_ms)
            if failures:
                raise failures.pop(0)
            written.extend(row.target_id for row in rows)

        rows = Rows("live.audit", write)
        for number in range(8):  # more than may wait: the writer of the third one waits for room
            rows.add(_row(number))
            await rows.room()
        await rows.flushed(10)
        assert written == [str(number) for number in range(8)]

    _run(body)
    assert waits[:7] == [80, 80, 80, 160, 320, 320, 80]  # longer with each refusal, and from the start once written
    assert [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR] == [
        "3 audit rows of streams could not be written yet"
    ]


def test_rows_that_cannot_be_written_before_the_hub_ends_are_named(caplog: pytest.LogCaptureFixture) -> None:
    async def body() -> None:
        def held(_rows: Sequence[AuditRow], _wait_ms: int) -> None:
            raise AuditHeld

        rows = Rows("live.audit", held)
        await rows.flushed(0.01)  # nothing waits
        rows.add(_row(7))
        await rows.flushed(0.05)

    _run(body)
    [record] = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert record.getMessage().startswith("audit row not written: run_stream.connect of 7 at ")
