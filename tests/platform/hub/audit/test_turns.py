"""U-HUB-audit-turns (ADR-1191): a device call that takes the audit lock waits for its turn without a thread and
without a connection (`agent_hub.audit.turns`)."""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
import time
from collections.abc import Callable, Coroutine, Iterator
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, cast

import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.audit import turns
from agent_hub.audit.chain import AUDIT_LOCK, BEFORE_LOCK
from agent_hub.db.pool import DEVICE_POOL_MAX, open_pool
from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.lock_waits import LIMIT, STEP
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.conftest import desk, fleet, fresh_chains, fresh_state, outbox, published, world
from tests.platform.hub.outbox.support import Outbox, item
from tests.platform.hub.outbox.test_job_memory import job

__all__ = ["desk", "fleet", "fresh_chains", "fresh_state", "outbox", "published", "world"]


@pytest.fixture
def hub_pool(migrated_db: HubDatabase) -> Iterator[Any]:
    """The hub's pool with as many connections as the served hub's device lane. The four of the other suites' pool
    would bound the waiting registrations themselves, and leave no connection to look at them."""
    pool = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=DEVICE_POOL_MAX)
    try:
        yield pool
    finally:
        pool.close()


def before_lock(waits: bool) -> None:
    told = BEFORE_LOCK.get()
    assert told is not None
    told(waits)


def test_the_next_writer_waits_in_the_process_until_the_one_ahead_has_ended() -> None:
    """It waits before it asks the database, once for its transaction, and not at all outside the block."""
    order: list[str] = []
    waiting = threading.Event()

    def second() -> None:
        with turns.next_writer():
            waiting.set()
            before_lock(True)
            order.append("second")
            before_lock(True)

    thread = threading.Thread(target=second)
    with turns.next_writer():
        before_lock(True)
        thread.start()
        assert waiting.wait(LIMIT)
        time.sleep(0.05)
        order.append("first")
    thread.join(LIMIT)
    assert order == ["first", "second"]
    assert BEFORE_LOCK.get() is None


def test_the_next_writer_asks_the_database_after_its_time_and_does_not_wait_after_a_try(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the database finds two transactions that wait for each other; one that has the lock waits for nobody."""
    monkeypatch.setattr(turns, "NEXT_SECONDS", 0.02)
    asked: list[bool] = []

    def other(waits: bool) -> None:
        with turns.next_writer():
            before_lock(waits)
            asked.append(waits)

    with turns.next_writer():
        before_lock(True)
        for waits in (True, False):
            monkeypatch.setattr(turns, "NEXT_SECONDS", 0.02 if waits else 10 * LIMIT)
            thread = threading.Thread(target=other, args=(waits,))
            thread.start()
            thread.join(LIMIT)
            assert not thread.is_alive()
    assert asked == [True, False]


def test_no_more_than_the_turns_run_at_once_in_the_order_of_the_calls() -> None:
    found = turns.Turns(2)
    lock = threading.Lock()
    begun: list[int] = []
    running = most = 0
    free = [threading.Event() for _ in range(6)]

    def work(number: int) -> int:
        nonlocal running, most
        with lock:
            begun.append(number)
            running += 1
            most = max(most, running)
        free[number].wait(LIMIT)
        with lock:
            running -= 1
        return number

    async def scene() -> list[int]:
        tasks = [asyncio.create_task(found.run(partial(work, number))) for number in range(6)]
        for first in (0, 2, 4):
            until = time.monotonic() + LIMIT
            while len(begun) < first + 2:
                assert time.monotonic() < until, f"only {begun} began"
                await asyncio.sleep(STEP)
            await asyncio.sleep(0.05)
            assert sorted(begun[first:]) == [first, first + 1]  # both still run, and no other began
            free[first].set()
            free[first + 1].set()
        return await asyncio.gather(*tasks)

    assert asyncio.run(scene()) == list(range(6))
    assert most == 2


def test_a_cancelled_call_keeps_its_turn_until_its_work_ends() -> None:
    found = turns.Turns(1)
    begun, free = threading.Event(), threading.Event()
    order: list[str] = []

    def first() -> None:
        begun.set()
        free.wait(10)
        order.append("first")

    async def scene() -> None:
        call = asyncio.create_task(found.run(first))
        await asyncio.to_thread(begun.wait, 10)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        second = asyncio.create_task(found.run(lambda: order.append("second")))
        await asyncio.sleep(0.05)
        assert order == []
        free.set()
        await second

    asyncio.run(scene())
    assert order == ["first", "second"]


def test_the_wait_for_a_turn_counts_under_the_request_that_waited() -> None:
    """The line `hub.slow` names it (`turn_wait_ms`): the wait holds no thread, no connection and no statement, so no
    other part of the line shows it. The call that had its turn at once counts only the time until its work began.

    No bound of it depends on how fast the machine schedules: the hold is measured from a moment at which the second
    call waits already, and the first call's wait is compared with the time until its work had begun."""
    found = turns.Turns(1)
    begun, free = threading.Event(), threading.Event()

    def first() -> None:
        begun.set()
        free.wait(LIMIT)

    async def call(owner: timing.Owner, work: Callable[[], None], entered: asyncio.Event) -> None:
        timing.CURRENT.set(owner)  # a task has a context of its own, as a request has
        entered.set()  # nothing gives the loop away between here and the begin of the wait in `run`
        await found.run(work)

    async def scene() -> tuple[timing.Owner, timing.Owner, float, float]:
        ahead, behind = timing.Owner("POST", "/v1/device/outbox"), timing.Owner("POST", "/v1/device/outbox")
        called = time.perf_counter()
        one = asyncio.create_task(call(ahead, first, asyncio.Event()))
        await asyncio.to_thread(begun.wait, LIMIT)
        before_work = time.perf_counter() - called
        entered = asyncio.Event()
        two = asyncio.create_task(call(behind, lambda: None, entered))
        await entered.wait()  # the second call is in `run` and waits: the hold begins only now
        held = await _slept(0.2)
        free.set()
        await asyncio.gather(one, two)
        return ahead, behind, before_work, held

    ahead, behind, before_work, held = asyncio.run(scene())
    assert behind.turn_wait_seconds >= held > 0
    assert ahead.turn_wait_seconds <= before_work  # its wait ended before its work began: the hold is not in it
    assert (behind.thread_wait_seconds, behind.pool_wait_seconds) == (0.0, 0.0)  # it is in no other part


def test_a_request_cancelled_while_its_work_waits_for_a_turn_names_the_wait_it_had(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The work of a cancelled request is kept and gets its turn later, when the request's line `hub.slow` is written
    already: the line names the wait up to the request's end, not 0, and the turn adds only the rest. The kept work
    runs to its end all the same."""
    found = turns.Turns(1)
    begun, free = threading.Event(), threading.Event()
    done: list[str] = []
    caplog.set_level(logging.WARNING, logger=timing.LOGGER)
    monkeypatch.setattr(timing, "TIMINGS", timing.Timings())
    monkeypatch.setattr(timing, "SLOW_SECONDS", 1e-9)
    clocks: list[timing.RequestClock] = []

    def first() -> None:
        begun.set()
        free.wait(LIMIT)

    async def request(entered: asyncio.Event) -> None:
        clock = timing.begin({"type": "http", "method": "POST"}, time.perf_counter())
        clocks.append(clock)
        timing.route_found("/v1/device/outbox", "plain")
        try:
            entered.set()  # nothing gives the loop away between here and the begin of the wait in `run`
            await found.run(lambda: done.append("kept"))
        finally:
            clock.finish()

    async def scene() -> tuple[float, float, float, float]:
        ahead = asyncio.create_task(found.run(first))
        await asyncio.to_thread(begun.wait, LIMIT)
        entered = asyncio.Event()
        created = time.perf_counter()
        call = asyncio.create_task(request(entered))
        await entered.wait()
        held = await _slept(0.05)
        call.cancel()  # the client leaves while the turn is still held by the call ahead
        with pytest.raises(asyncio.CancelledError):
            await call
        at_the_line = clocks[0].owner.turn_wait_seconds  # the turn is not free yet: what the line was written with
        assert done == []
        rest = await _slept(0.05)
        free.set()
        await ahead
        async with asyncio.timeout(LIMIT):  # the kept work of the cancelled request runs
            while not done or turns._KEPT:
                await asyncio.sleep(STEP)
        return held, at_the_line, rest, time.perf_counter() - created

    held, at_the_line, rest, whole = asyncio.run(scene())
    assert done == ["kept"]
    [line] = [record.getMessage() for record in caplog.records if record.getMessage().startswith("hub.slow ")]
    fields = dict(part.split("=", 1) for part in line.split(" ")[1:])
    assert (fields["route"], fields["status"]) == ("/v1/device/outbox", str(timing.CLIENT_GONE))
    assert at_the_line >= held > 0
    assert float(fields["turn_wait_ms"]) == pytest.approx(at_the_line * 1000, abs=0.06)  # the line has one decimal
    assert float(fields["turn_wait_ms"]) <= float(fields["ms"]) + 0.1  # a wait within the request
    # the turn it got later added the rest of the wait and nothing twice: all of it lies within the scene
    assert at_the_line + rest <= clocks[0].owner.turn_wait_seconds <= whole
    assert (clocks[0].owner._turn_waits, timing.TIMINGS.failures) == ([], 0)


@pytest.mark.parametrize("started", [False, True], ids=["before it ran", "while it waited for its turn"])
def test_a_wait_ends_with_its_task_when_that_is_cancelled(started: bool) -> None:
    """The kept task itself is cancelled, not the request that waits for it: before its first step, so none of its own
    code runs, a `finally` included, or while it waits for the turn. Either way its wait runs no more, the owner counts
    nothing on, and the turn is not lost."""
    found = turns.Turns(1)
    begun, free = threading.Event(), threading.Event()
    ran: list[str] = []
    owner = timing.Owner("POST", "/v1/device/outbox")

    def first() -> None:
        begun.set()
        free.wait(LIMIT)

    async def call() -> None:
        timing.CURRENT.set(owner)  # a task has a context of its own, as a request has
        await found.run(lambda: ran.append("cancelled"))

    def state(task: asyncio.Task[Any]) -> str:
        return inspect.getcoroutinestate(cast(Coroutine[Any, Any, Any], task.get_coro()))

    async def scene() -> str:
        ahead = asyncio.create_task(found.run(first))
        await asyncio.to_thread(begun.wait, LIMIT)
        before = set(turns._KEPT)
        outer = asyncio.create_task(call())
        async with asyncio.timeout(LIMIT):
            while not turns._KEPT - before:  # the first step of the call makes the kept task, which has not run yet
                await asyncio.sleep(0)
            [inner] = turns._KEPT - before
            while started and state(inner) == inspect.CORO_CREATED:
                await asyncio.sleep(0)
        assert (state(inner) == inspect.CORO_CREATED) is not started
        assert len(owner._turn_waits or []) == 1  # its wait runs
        inner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await outer
        assert owner._turn_waits == []
        counted = owner.turn_wait_seconds
        owner.turn_waits_so_far(time.perf_counter() + 1000.0)  # the line of its request, written much later
        assert owner.turn_wait_seconds == counted
        free.set()
        await ahead
        return await found.run(lambda: "next")

    assert asyncio.run(scene()) == "next"
    assert ran == []


async def _slept(seconds: float) -> float:
    """Sleep `seconds` and answer how long it really was."""
    since = time.perf_counter()
    await asyncio.sleep(seconds)
    return time.perf_counter() - since


def test_a_failure_is_the_calls_answer_and_ends_its_turn() -> None:
    found = turns.Turns(1)

    def fail() -> None:
        raise ValueError("lost")

    async def scene() -> str:
        with pytest.raises(ValueError, match="lost"):
            await found.run(fail)
        return await found.run(lambda: "next")

    assert asyncio.run(scene()) == "next"


def test_what_follows_the_work_of_a_cancelled_call_runs_all_the_same() -> None:
    """Also of a call that still waited for its turn: its transaction runs later, and its frames go out with it."""
    found = turns.Turns(1)
    begun, free = threading.Event(), threading.Event()
    sent: list[str] = []

    def work() -> None:
        begun.set()
        free.wait(LIMIT)

    async def call(name: str) -> None:
        await found.run(work)
        sent.append(name)

    async def scene() -> None:
        calls = [asyncio.create_task(turns.kept(call(name))) for name in ("running", "queued")]
        await asyncio.to_thread(begun.wait, LIMIT)
        for one in calls:
            one.cancel()
        assert [type(end) for end in await asyncio.gather(*calls, return_exceptions=True)] == [
            asyncio.CancelledError
        ] * 2
        assert sent == []
        free.set()
        until = time.monotonic() + LIMIT
        while len(sent) < 2:
            assert time.monotonic() < until, sent
            await asyncio.sleep(STEP)

    asyncio.run(scene())
    assert sent == ["running", "queued"]
    assert not turns._KEPT


def test_the_turns_of_an_ended_loop_are_dropped() -> None:
    found = turns.Turns(1)

    async def scene() -> None:
        await asyncio.gather(*(found.run(lambda: time.sleep(STEP)) for _ in range(2)))  # one waits: bound to the loop

    for _ in range(3):
        asyncio.run(scene())
    assert len(found._loops) == 1


def test_a_push_takes_a_turn_when_one_of_its_items_may_take_the_audit_lock(
    outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session = outbox.session()
    status = outbox.scene.wg_event(outbox.device, "session.status", task=task, session=session)
    asked: list[None] = []
    run = turns.PUSHES.run

    async def counted(work: Callable[[], Any]) -> Any:
        asked.append(None)
        return await run(work)

    monkeypatch.setattr(turns.PUSHES, "run", counted)
    pushes = [
        ([outbox.output(1, session), outbox.usage(2, session)], 0),  # measurements and output wait for no lock
        ([outbox.event(3, status)], 1),  # an event with an audit row of its own, no report beside it
        ([outbox.usage(4, session), outbox.transition(5, session, "idle")], 1),
        ([item(6, "job_memory", job(session))], 0),
    ]
    for items, expected in pushes:
        asked.clear()
        assert {found[1] for found in outbox.statuses(*items)} == {"ok"}
        assert len(asked) == expected
    asked.clear()
    assert [found[1] for found in outbox.statuses(outbox.usage(7, new_id()))] == ["rejected"]
    assert asked == []  # the audit row of a refused item, while the lock is free


def test_a_refused_item_of_a_push_without_a_turn_waits_for_the_audit_lock_only_in_its_turn(
    outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing says before a push of measurements or session output runs that one of its items is refused. While another
    transaction holds the audit lock such a push gives its thread and its connection back and asks for a turn: until it
    gets one no transaction of it is open, and then it stores its items once."""
    other_device = outbox.scene.other_device
    own, foreign = outbox.session()[1], outbox.session(other_device)[1]
    pushes = [
        (outbox.device, [outbox.usage(1, own), outbox.usage(2, new_id())]),  # refused by its handler
        (other_device, [outbox.output(1, foreign, device=other_device), outbox.output(2, own, device=other_device)]),
    ]  # the second: an event of a session of another device, refused by the checks of the events
    asked: list[None] = []
    free = threading.Event()
    run = turns.PUSHES.run

    async def held(work: Callable[[], Any]) -> Any:
        asked.append(None)
        while not free.is_set():
            await asyncio.sleep(STEP)
        return await run(work)

    monkeypatch.setattr(turns.PUSHES, "run", held)
    with ThreadPoolExecutor(len(pushes)) as callers:
        with outbox.hub.pool.connection() as other, other.transaction():
            other.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            answers = [callers.submit(outbox.statuses, *items, device=device) for device, items in pushes]
            until = time.monotonic() + LIMIT
            try:
                while len(asked) < len(pushes):
                    assert not _waiting(other), "a push waits for the audit lock without a turn"
                    assert time.monotonic() < until, f"{len(asked)} pushes asked for a turn"
                    time.sleep(STEP)
                assert _open(other) == 0
            finally:
                free.set()  # also after a failure: the callers end, and the test says what failed
            while _waiting(other) < len(pushes):
                assert time.monotonic() < until, "the pushes never waited in their turns"
                time.sleep(STEP)
        found = [[status for _seq, status, _error in answer.result()] for answer in answers]
    assert found == [["ok", "rejected"]] * 2
    assert len(asked) == len(pushes)
    assert [len(outbox.receipts(device)) for device, _items in pushes] == [2, 2]
    assert len(outbox.rejected_audit()) == 2


def test_the_turns_leave_half_of_the_device_pool() -> None:
    assert turns.PUSHES.most + turns.REGISTRATIONS.most <= DEVICE_POOL_MAX // 2


def test_all_turns_leave_connections_to_the_reads_of_the_devices() -> None:
    assert turns.PUSHES.most + turns.REGISTRATIONS.most + turns.WRITERS.most <= DEVICE_POOL_MAX - 3


def test_many_registrations_behind_the_audit_lock_leave_connections_to_other_calls(
    outbox: Outbox, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another writer holds the audit lock and more registrations arrive than the pool has connections: only as many as
    the line has places begin and wait in the database, another device call is answered meanwhile, and all of them are
    answered once the lock is free.

    No step of it is judged by a clock: the test goes on when every registration asked for its turn and the places wait
    for the lock, however long the machine takes for that, and fails at once when one ends early or one more than the
    places begins. Only the hard limit of every test (`tests/platform/conftest.py`) ends a scene that never comes, with
    the stacks of all threads."""
    ops = Ops(outbox, fleet)
    session = ops.session()[1]
    bodies = [ops.request(session) for _ in range(DEVICE_POOL_MAX + 2)]
    pool, most, run = ops.hub.pool, turns.LINE.most, turns.REGISTRATIONS.run
    asked: list[None] = []
    begun: list[None] = []

    async def counted(work: Callable[[], Any]) -> Any:
        def begins() -> Any:
            begun.append(None)
            return work()

        asked.append(None)
        return await run(begins)

    monkeypatch.setattr(turns.REGISTRATIONS, "run", counted)
    with ThreadPoolExecutor(len(bodies)) as callers:
        with pool.connection() as other, other.transaction():
            other.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            answers = [callers.submit(ops.register, body) for body in bodies]

            def held() -> None:
                early = [answer.result().text for answer in answers if answer.done()]
                assert not early, f"registrations ended before the audit lock: {early}"
                assert len(begun) <= most, f"{len(begun)} registrations began, {most} places"
                waits = _waiting(other)  # read first: a registration asks for its turn before it waits for the lock
                assert asked or not waits, f"{waits} registrations wait for the audit lock without a turn"

            # asked on the holder's own connection: the look at the scene needs none of the pool it judges
            while len(asked) < len(bodies) or _waiting(other) < most:
                held()
                time.sleep(STEP)
            assert fleet.client(ops.device).get("/v1/device/state").status_code == 200
            held()
            assert _waiting(other) == most
        assert [answer.result().json() for answer in answers] == [{"state": "accepted"}] * len(bodies)


def test_all_kinds_together_have_the_places_of_one_line() -> None:
    """One more work than places, each of another kind: the last waits without a thread until a place is free."""
    line = turns.Line(2)
    kinds = [turns.Turns(2, line=line), turns.Turns(6, line=line, first=True), turns.Turns(2, line=line)]
    begun: list[int] = []
    free = [threading.Event() for _ in kinds]

    def work(number: int) -> None:
        begun.append(number)
        free[number].wait(LIMIT)

    async def scene() -> None:
        calls = []
        for number, kind in enumerate(kinds):
            calls.append(asyncio.create_task(kind.run(partial(work, number))))
            async with asyncio.timeout(LIMIT):
                while len(begun) < min(number + 1, line.most):
                    await asyncio.sleep(STEP)
        await asyncio.sleep(0.05)
        assert begun == [0, 1]
        free[1].set()
        async with asyncio.timeout(LIMIT):
            while len(begun) < 3:
                await asyncio.sleep(STEP)
        for one in free:
            one.set()
        await asyncio.gather(*calls)

    asyncio.run(scene())
    assert (begun, line._busy) == ([0, 1, 2], 0)


def test_who_goes_first_has_the_next_place_but_not_every_one() -> None:
    line = turns.Line(1)
    given: list[str] = []

    def asks(name: str, first: bool) -> turns.Place:
        return line.ask(lambda: given.append(name), first=first)

    held = [asks("held", False)]
    held += [asks(f"other {number}", False) for number in range(2)]
    held += [asks(f"first {number}", True) for number in range(turns.FIRST_IN_A_ROW + 2)]
    for _ in held:
        line.leave(next(place for place in held if place.taken))
    row = [f"first {number}" for number in range(turns.FIRST_IN_A_ROW + 2)]
    cut = turns.FIRST_IN_A_ROW
    assert given == ["held", *row[:cut], "other 0", *row[cut:], "other 1"]
    assert line._busy == 0


def test_a_place_nobody_takes_any_more_goes_to_the_next() -> None:
    line = turns.Line(1)
    given: list[str] = []
    held = line.ask(lambda: None)
    gone = line.ask(lambda: False)  # its event loop is closed
    left = line.ask(lambda: given.append("left"))
    last = line.ask(lambda: given.append("last"))
    line.leave(left)  # it stops waiting
    line.leave(held)
    line.leave(held)  # a second call does nothing
    assert (given, gone.taken, last.taken, line._busy) == (["last"], False, True, 1)
    line.leave(last)
    assert line._busy == 0


def test_a_job_waits_for_a_place_only_as_long_as_it_says() -> None:
    line = turns.Line(1)
    with line.within(0) as first:
        assert first
        with line.within(STEP) as second:
            assert not second
        assert line._busy == 1  # the block without a place gave none back
    with line.within(0) as third:
        assert third
    assert line._busy == 0


def test_a_call_cancelled_while_it_waits_for_a_place_leaves_the_line() -> None:
    line = turns.Line(1)
    found = turns.Turns(1, line=line)
    held = line.ask(lambda: None)

    async def scene() -> str:
        before = set(turns._KEPT)
        call = asyncio.create_task(found.run(lambda: "lost"))
        async with asyncio.timeout(LIMIT):
            while not line._others:
                await asyncio.sleep(STEP)
        [inner] = turns._KEPT - before
        inner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert not line._others
        line.leave(held)
        return await found.run(lambda: "next")

    assert asyncio.run(scene()) == "next"
    assert line._busy == 0


def _open(connection: Any) -> int:
    """How many other transactions of this database are open now."""
    found = connection.execute(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()"
        " AND backend_type = 'client backend' AND xact_start IS NOT NULL"
    ).fetchone()
    return int(found[0])


def _waiting(connection: Any) -> int:
    """How many transactions of this database wait for the audit lock now."""
    found = connection.execute(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND objid = %s"
        " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())",
        (AUDIT_LOCK,),
    ).fetchone()
    return int(found[0])
