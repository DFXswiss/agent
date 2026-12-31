"""The ends of a stream wait behind no other device call (`agent_hub.stream.backlog`).

On 2026-12-31 most VMs placed on another device failed: the hub sent the tickets of a stream of calls only after each of
its two ends had waited for a thread of the device calls, and the runner had given up by then. The first test holds the
hub in that state - every thread of the device calls taken, a heartbeat waiting for one, the audit lock held by another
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
from datetime import UTC, datetime
from functools import partial
from typing import Any, cast
from unittest.mock import patch

import pytest
from psycopg.errors import LockNotAvailable

from agent_hub.audit.chain import AUDIT_LOCK, AuditHeld, AuditRow
from agent_hub.http import timing
from agent_hub.stream import backlog
from agent_hub.stream.backlog import Asked, Backlog, Rows
from agent_hub.stream.ws import INTERNAL, DeviceSocket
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


def test_both_ends_get_their_tickets_while_the_device_calls_and_the_audit_lock_are_taken(
    hub: HubHarness, live: LiveHub, scene: Moves, relay: Any
) -> None:
    placement = _running(scene)
    source, target = _device(live, scene, scene.short), _device(live, scene, scene.room)
    for socket in (source, target):
        _settled(live, socket, placement)  # the hub reads the socket: what follows its connection is done
    beat = json.dumps({"type": "heartbeat", "capacity": dict(CAPACITY), "sessions": [], "vms": []})
    with _device_threads_taken(live) as executor, _audit_lock_held(hub):
        for socket in (source, target):
            socket.send(beat)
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

    def writer() -> None:
        while not ended.is_set():
            with _audit_lock_held(hub):
                time.sleep(0.15)

    writers = [threading.Thread(target=writer) for _ in range(2)]
    for thread in writers:
        thread.start()
    try:
        for socket, role in ((source, "source"), (target, "target")):
            _send(socket, "run.open", placement, role, phase=PHASE)
            assert _next(socket, "run.")["type"] == "run.relay"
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


def test_a_socket_with_too_much_open_work_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backlog, "WORK_PER_SOCKET", 2)

    async def body() -> None:
        go = asyncio.Event()

        async def wait() -> None:
            await go.wait()

        work = Backlog(_unexpected)
        for key in ("a", "b"):
            await work.add(key, wait)
        third = asyncio.ensure_future(work.add("c", wait))
        await asyncio.sleep(0.05)
        assert not third.done()
        go.set()
        await third
        await work.drained()

    _run(body)


def test_questions_that_wait_are_answered_together_and_a_failure_is_that_of_its_round() -> None:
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
        failed = await asyncio.gather(asked.ask(13), asked.ask(14), return_exceptions=True)
        assert [str(error) for error in failed] == ["away", "away"]
        assert rounds[2:] == [[13, 14], [13, 14]]  # asked once more, and no further time
        assert await asked.ask(5) == 10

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


def test_a_heartbeat_that_waits_when_its_socket_ends_is_not_begun() -> None:
    async def body() -> None:
        begun: list[int] = []
        go = asyncio.Event()
        socket = DeviceSocket(uuid.uuid4(), cast(Any, None), datetime.now(UTC))

        async def on_heartbeat(capacity: dict[str, int]) -> bool:
            begun.append(capacity["beat"])
            await go.wait()
            return True

        work = Backlog(_unexpected)
        for number in (1, 2):
            await work.add("heartbeat", partial(socket._beat, on_heartbeat, {"beat": number}))
        await asyncio.sleep(0.05)
        socket.close(INTERNAL)
        go.set()
        await work.drained()
        assert begun == [1]

    _run(body)


def _row(number: int) -> AuditRow:
    return AuditRow(datetime.now(UTC), "device", "run_stream.connect", "ok", uuid.uuid4(), target_id=str(number))


def test_rows_are_kept_in_their_order_until_they_are_written(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(backlog, "HELD_SECONDS", 0.01)
    monkeypatch.setattr(backlog, "RETRY_SECONDS", 0.01)
    monkeypatch.setattr(backlog, "ROWS_WAITING", 3)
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
        for number in range(8):  # more than may wait: the writer of the fourth one waits for room
            await rows.add(_row(number))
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
        await rows.add(_row(7))
        await rows.flushed(0.05)

    _run(body)
    [record] = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert record.getMessage().startswith("audit row not written: run_stream.connect of 7 at ")
