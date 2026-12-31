"""U-HUB-audit-turns (ADR-1191): a device call that takes the audit lock waits for its turn without a thread and
without a connection (`agent_hub.audit.turns`)."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any

import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.audit import turns
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.db.pool import DEVICE_POOL_MAX, open_pool
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.lock_waits import LIMIT, STEP
from tests.platform.hub.operations.support import Ops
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


def test_the_turns_leave_half_of_the_device_pool() -> None:
    assert turns.PUSHES.most + turns.REGISTRATIONS.most <= DEVICE_POOL_MAX // 2


def test_many_registrations_behind_the_audit_lock_leave_connections_to_other_calls(
    outbox: Outbox, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another writer holds the audit lock and more registrations arrive than the pool has connections: only their turns
    begin and wait in the database, another device call is answered meanwhile, and all of them are answered once the
    lock is free.

    No step of it is judged by a clock: the test goes on when every registration asked for its turn and the turns wait
    for the lock, however long the machine takes for that, and fails at once when one ends early or one more than the
    turns begins. Only the hard limit of every test (`tests/platform/conftest.py`) ends a scene that never comes, with
    the stacks of all threads."""
    ops = Ops(outbox, fleet)
    session = ops.session()[1]
    bodies = [ops.request(session) for _ in range(DEVICE_POOL_MAX + 2)]
    pool, most, run = ops.hub.pool, turns.REGISTRATIONS.most, turns.REGISTRATIONS.run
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
                assert len(begun) <= most, f"{len(begun)} registrations began, {most} turns"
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


def _waiting(connection: Any) -> int:
    """How many transactions of this database wait for the audit lock now."""
    found = connection.execute(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND objid = %s"
        " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())",
        (AUDIT_LOCK,),
    ).fetchone()
    return int(found[0])
