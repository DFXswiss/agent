"""U-RUN-notices: the observer `notices.prompts` of the guest's `session.state` records and the listener of the daemon
task `notices` (`agent_runner.notices.session_state`, `tasks.listen`; rule E-105)."""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from agent_runner.credentials import acting
from agent_runner.github import events
from agent_runner.notices import delivery, session_state, tasks
from agent_runner.sessions import records
from agent_runner.sessions.extensions import state_observers
from tests.platform.runner.modes.support import MAIN
from tests.platform.runner.modes.test_drivers import Env, _run
from tests.platform.runner.notices.test_early_stop_hand_over import KEY, PROMPT, Locking, _context, _idle, rig

__all__ = ["rig"]  # the fixture of the early stop's hand-over
OTHER = "0193000c-0000-7000-8000-0000000000e9"
NOTIFY = "SELECT pg_notify(%s, %s)"


def _journal(context: Any) -> Any:
    return SimpleNamespace(env=SimpleNamespace(context=context))


def test_the_observer_is_registered() -> None:
    assert "notices.prompts" in [observer.name for observer in state_observers()]


@pytest.mark.parametrize("state", sorted(session_state.DECIDED))
def test_only_the_answer_to_a_prompt_that_holds_jobs_wakes_and_only_after_the_commit(
    store_dsn: str, state: str
) -> None:
    """What another connection sends while the page's transaction is open arrives first; a page rolled back, another
    prompt, an ID that is none and another state send nothing."""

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
        listener = await psycopg.AsyncConnection.connect(store_dsn, autocommit=True)
        async with listener, pool.connection() as other:
            await listener.execute(f"LISTEN {delivery.CHANNEL}")
            async with pool.connection() as conn:
                async with conn.transaction():
                    await session_state.observe(journal, conn, found, {"state": state, "prompt_id": PROMPT})
                    await other.execute(NOTIFY, (delivery.CHANNEL, "still open"))
                async with conn.transaction(force_rollback=True):
                    await session_state.observe(journal, conn, found, {"state": state, "prompt_id": PROMPT})
                for record in (
                    {"state": state, "prompt_id": OTHER},
                    {"state": state, "prompt_id": "x"},
                    {"state": state},
                    {"state": "idle", "prompt_id": PROMPT},
                ):
                    await session_state.observe(journal, conn, found, record)
            await other.execute(NOTIFY, (delivery.CHANNEL, "end"))
            heard = [item.payload async for item in listener.notifies(timeout=30, stop_after=3)]
        assert heard == ["still open", "", "end"]

    _run(store_dsn, body)


def test_a_wait_ends_with_its_prompt_and_with_its_session() -> None:
    async def body() -> None:
        ctx = _context()
        works: Any = SimpleNamespace(id=MAIN, state="working")
        delivery.observed(ctx, works, PROMPT)  # no fetch ran yet: nothing waits
        assert not hasattr(ctx, delivery.ATTRIBUTE)
        waits = delivery.memory(ctx).waits
        waits.update({PROMPT: delivery.Wait(MAIN), KEY: delivery.Wait(MAIN), OTHER: delivery.Wait(OTHER)})
        delivery.observed(ctx, works, PROMPT)
        assert set(waits) == {KEY, OTHER}
        ended: Any = SimpleNamespace(id=MAIN, state="stopped")
        delivery.observed(ctx, ended, None)
        assert set(waits) == {OTHER}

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
        delivery.observed(ctx, rests, None)
        assert (delivery._pause(ctx), woken.is_set()) == (5, True)
        woken.clear()
        clock[0] += 2
        delivery.observed(ctx, rests, None)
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
