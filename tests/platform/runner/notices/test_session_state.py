"""U-RUN-notices: the observer `notices.prompts` of the guest's `session.state` records and the listener of the daemon
task `notices` (`agent_runner.notices.session_state`, `tasks.listen`; rule E-105)."""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from agent_runner.credentials import acting
from agent_runner.github import events
from agent_runner.guestlink.client import JournalRecord
from agent_runner.notices import delivery, session_state, tasks
from agent_runner.sessions import records
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.extensions import state_observers
from tests.platform.runner.modes.support import MAIN
from tests.platform.runner.modes.test_drivers import Env, _run
from tests.platform.runner.notices.test_early_stop_hand_over import KEY, PROMPT, VM, Locking, _context, _idle, rig

__all__ = ["rig"]  # the fixture of the early stop's hand-over
OTHER = "0193000c-0000-7000-8000-0000000000e9"
NOTIFY = "SELECT pg_notify(%s, %s)"


def _journal(context: Any, **env: Any) -> VmJournal:
    handlers = {"session.state": _report, "session.hook": _rejected, "guest.error": _broken}
    vm: Any = SimpleNamespace(id=VM)
    return VmJournal(cast(Any, SimpleNamespace(context=context, **env)), vm, handlers=handlers)


async def _report(journal: Any, conn: AsyncConnection[Any], record: JournalRecord) -> None:
    """A guest's report as the journal applies it: the transition, the refusal of a prompt, then the observer."""
    if record.body["state"] == "prompt_refused":
        await acting.prompt_refused(conn, MAIN, record.body["prompt_id"])
    else:
        await records.update(conn, MAIN, state=record.body["state"])
    found = await records.get(conn, MAIN)
    assert found is not None
    await session_state.observe(journal, conn, found, record.body)


async def _rejected(journal: Any, conn: AsyncConnection[Any], record: JournalRecord) -> None:
    """The same, and then the record is refused: its savepoint is rolled back, the page goes on."""
    await _report(journal, conn, record)
    raise ValueError("refused")


async def _broken(_journal: Any, _conn: AsyncConnection[Any], _record: JournalRecord) -> None:
    raise RuntimeError("store")


def _page(*bodies: tuple[str, dict[str, Any]]) -> list[JournalRecord]:
    return [JournalRecord(seq, "2026-12-31T00:00:00.000Z", MAIN, kind, body) for seq, (kind, body) in enumerate(bodies)]


def test_the_observer_is_registered() -> None:
    assert "notices.prompts" in [observer.name for observer in state_observers()]


@pytest.mark.parametrize("state", sorted(session_state.DECIDED))
def test_only_the_answer_to_a_prompt_that_holds_jobs_wakes_and_only_after_the_commit(
    store_dsn: str, state: str
) -> None:
    """What another connection sends while the page's transaction is open arrives first; a prompt the
    store holds as undecided, a page rolled back, another prompt, an ID that is none and another state send nothing."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        await _idle(pool)
        async with pool.connection() as conn:
            for prompt in (PROMPT, OTHER):
                await acting.continuation(conn, session_id=MAIN, prompt_id=prompt, actor_id=None, cause="mode")
            await conn.execute(
                "UPDATE runner.platform_prompt SET notice_covers = ARRAY[%s]::uuid[] WHERE prompt_id = %s",
                (KEY, PROMPT),
            )
            found = await records.get(conn, MAIN)
        assert found is not None
        journal = _journal(_context())
        record = {"state": state, "prompt_id": PROMPT}
        listener = await psycopg.AsyncConnection.connect(store_dsn, autocommit=True)
        async with listener, pool.connection() as other:
            await listener.execute(f"LISTEN {delivery.CHANNEL}")
            async with pool.connection() as conn:  # not decided in the store, as after an earlier attempt's refusal
                await session_state.observe(journal, conn, found, record)
            async with pool.connection() as conn:
                if state == "prompt_accepted":
                    await acting.prompt_accepted(conn, MAIN, PROMPT)
                else:
                    await acting.prompt_refused(conn, MAIN, PROMPT)
            async with pool.connection() as conn:
                async with conn.transaction():
                    await session_state.observe(journal, conn, found, record)
                    await other.execute(NOTIFY, (delivery.CHANNEL, "still open"))
                async with conn.transaction(force_rollback=True):
                    await session_state.observe(journal, conn, found, record)
                for other_record in (
                    {"state": state, "prompt_id": OTHER},
                    {"state": state, "prompt_id": "x"},
                    {"state": state},
                    {"state": "idle", "prompt_id": PROMPT},
                ):
                    await session_state.observe(journal, conn, found, other_record)
            await other.execute(NOTIFY, (delivery.CHANNEL, "end"))
            heard = [item.payload async for item in listener.notifies(timeout=30, stop_after=3)]
        assert heard == ["still open", "", "end"]

    _run(store_dsn, body)


def test_a_wait_ends_with_its_prompt_and_with_its_session() -> None:
    async def body() -> None:
        ctx = _context()
        works: Any = SimpleNamespace(id=MAIN, state="working")
        delivery.observed(ctx, works, PROMPT, 1.0)  # no fetch ran yet: nothing waits
        assert not hasattr(ctx, delivery.ATTRIBUTE)
        waits = delivery.memory(ctx).waits
        waits.update({PROMPT: delivery.Wait(MAIN), KEY: delivery.Wait(MAIN), OTHER: delivery.Wait(OTHER)})
        delivery.observed(ctx, works, PROMPT, 1.0)
        assert set(waits) == {KEY, OTHER}
        ended: Any = SimpleNamespace(id=MAIN, state="stopped")
        delivery.observed(ctx, ended, None, 1.0)
        assert set(waits) == {OTHER}

    asyncio.run(body())


def test_a_page_rolled_back_changes_no_wait(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The session rested for `PENDING_S` less a second. Neither a page whose transaction is rolled back nor a record
    whose savepoint is takes a second of it or ends the wait; the same reports in a committed page do."""
    clock = [1000.0]
    monkeypatch.setattr(delivery, "_now", lambda: clock[0])
    works = ("session.state", {"state": "working"})
    refused = ("session.state", {"state": "prompt_refused", "prompt_id": PROMPT})

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        await _idle(pool)

        @asynccontextmanager
        async def transaction() -> AsyncIterator[AsyncConnection[Any]]:
            async with pool.connection() as conn, conn.transaction():
                yield conn

        async with pool.connection() as conn:
            await acting.continuation(
                conn, session_id=MAIN, prompt_id=PROMPT, actor_id=None, cause="mode", holds_jobs=True
            )
        ctx = _context()
        waits = delivery.memory(ctx).waits
        rested = delivery.PENDING_S - 1
        waits[PROMPT] = delivery.Wait(MAIN, since=clock[0] - rested)
        before = replace(waits[PROMPT])
        journal = _journal(ctx, transaction=transaction, log=lambda _line: None)
        with pytest.raises(RuntimeError):
            await journal.handle(_page(works, refused, ("guest.error", {})))
        assert waits == {PROMPT: before}
        await journal.handle(_page(("session.hook", {"state": "working"})))
        assert (waits, journal.skipped) == ({PROMPT: before}, 1)
        await journal.handle(_page(works))
        assert waits == {PROMPT: delivery.Wait(MAIN, rested=rested, since=None, newest=clock[0])}
        await journal.handle(_page(refused))
        assert waits == {}

    _run(store_dsn, body)


def test_a_report_told_after_a_fetch_read_a_newer_state_changes_nothing() -> None:
    """The journal tells the waits only after its commit: a fetch may have read the state after it meanwhile."""

    async def body() -> None:
        ctx = _context()
        wait = delivery.memory(ctx).waits[PROMPT] = delivery.Wait(MAIN)
        assert wait.seen(False, 10.0) == 0
        rests: Any = SimpleNamespace(id=MAIN, state="idle")
        delivery.observed(ctx, rests, None, 9.0)
        assert (wait.since, wait.rested, delivery._wake(ctx).is_set()) == (None, 0.0, False)
        delivery.observed(ctx, rests, None, 11.0)
        assert (wait.since, delivery._wake(ctx).is_set()) == (11.0, True)

    asyncio.run(body())


def test_the_loop_sleeps_to_the_end_of_the_first_wait_of_a_session_that_rests(monkeypatch: pytest.MonkeyPatch) -> None:
    """A wait whose session works has no end yet; it wakes the loop once that session rests, and only then."""
    clock = [1000.0]
    monkeypatch.setattr(delivery, "_now", lambda: clock[0])

    async def body() -> None:
        ctx = _context()
        assert delivery._pause(ctx) == events.TICK_S
        waits = delivery.memory(ctx).waits
        waits[PROMPT] = delivery.Wait(MAIN, rested=delivery.PENDING_S - 5)
        assert delivery._pause(ctx) == events.TICK_S
        woken = delivery._wake(ctx)
        rests: Any = SimpleNamespace(id=MAIN, state="idle")
        delivery.observed(ctx, rests, None, clock[0])
        assert (delivery._pause(ctx), woken.is_set()) == (5, True)
        woken.clear()
        clock[0] += 2
        delivery.observed(ctx, rests, None, clock[0])
        assert (delivery._pause(ctx), woken.is_set()) == (3, False)
        clock[0] += 3
        assert delivery._pause(ctx) == events.TICK_S  # ended: it never makes the loop spin

    asyncio.run(body())


def test_a_wait_begins_anew_with_a_new_registration_of_its_prompt(store_dsn: str, rig: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig(Locking(Env(pool)))
        await _idle(pool)
        ctx = _context()
        delivery.memory(ctx).waits[PROMPT] = delivery.Wait(MAIN, rested=delivery.PENDING_S)
        notice = delivery.Notice(KEY, "coordinator", MAIN, PROMPT, "Review 1 is due.", "a job.", (KEY,))
        assert await delivery.hand(ctx, notice) == delivery.DELIVERED
        assert delivery.memory(ctx).waits == {}

    _run(store_dsn, body)


def test_the_listener_wakes_the_fetch_and_reconnects(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        woken = asyncio.Event()
        monkeypatch.setattr(delivery, "wake", lambda _context: woken.set())
        listener = asyncio.ensure_future(tasks.listen(SimpleNamespace(dsn=store_dsn)))
        await asyncio.wait_for(woken.wait(), 30)  # once at connect: a notification may have been missed
        woken.clear()
        async with pool.connection() as conn:
            await conn.execute(NOTIFY, (delivery.CHANNEL, ""))
        await asyncio.wait_for(woken.wait(), 30)
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)
        sleeps: list[float] = []

        async def stop_after_one(seconds: float) -> None:
            sleeps.append(seconds)
            raise asyncio.CancelledError

        host = SimpleNamespace(sleep=stop_after_one)
        broken = SimpleNamespace(dsn="postgresql://127.0.0.1:1/x", log=io.StringIO(), host=host)
        with pytest.raises(asyncio.CancelledError):
            await tasks.listen(broken)
        assert sleeps == [tasks.LISTEN_RETRY_S]
        assert broken.log.getvalue().startswith("runner.notices listen_failed error=")

    _run(store_dsn, body)
