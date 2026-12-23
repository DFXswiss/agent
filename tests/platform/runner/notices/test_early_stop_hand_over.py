"""#2194, Review 2 at 60f3a92: the hub's continuation of an early stop goes to its session only while that session is
idle at the very turn end it answers (`agent_runner.notices.delivery.IDLE_ONLY`).

Every case runs the real hand-over - `delivery.hand` and `modes.drivers.deliver` on the runner's store - with only the
guest and the session's VM stood in for (`tests/platform/runner/modes/test_drivers.py`): a suspended session is never
resumed for it, a waiting instruction of a person is never handed first and followed by it, and a prompt of a person
accepted or waiting while the hand-over waited for the session's lock leaves the continuation `held`, which the hub
then stops listing. Red on the old state: the hand-over admitted `suspended`, resumed the session for the continuation,
handed a waiting instruction first and then the continuation, and read the turn only before it took the lock.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg_pool import AsyncConnectionPool

from agent_runner.modes import drivers
from agent_runner.notices import delivery
from agent_runner.prompts import wake as prompts_wake
from agent_runner.sessions import records
from tests.platform.runner.modes.support import MAIN, TASK, session
from tests.platform.runner.modes.test_drivers import Deliverer, Env, _run

KEY = "0193000c-0000-7000-8000-0000000000e1"
PROMPT = "0193000c-0000-7000-8000-0000000000e2"
EVENT = "0193000c-0000-7000-8000-0000000000e3"
TEXT = "You ended your turn with a question. Decide it yourself by the principle and go on."
LINE = "the platform continues the work."
NOTICE = delivery.Notice(KEY, "early_stop", MAIN, PROMPT, TEXT, LINE, (KEY,))


class Locking(Deliverer):
    """The deliverer double whose session lock runs `entered` once it is taken: what happened while the hand-over
    waited for it."""

    def __init__(self, env: Env, entered: Callable[[], Awaitable[None]] | None = None) -> None:
        super().__init__(env)
        self.entered = entered

    def lock(self, _session_id: str) -> Any:
        deliverer = self

        @asynccontextmanager
        async def held() -> AsyncIterator[None]:
            if deliverer.entered is not None:
                await deliverer.entered()
            yield

        return held()


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Callable[[Locking], None]:
    """Routes the hand-over to the deliverer double; the session's VM runs."""

    async def vm_running(_env: Any, _session: Any) -> Any:
        return SimpleNamespace(id="vm-00000001")

    monkeypatch.setattr(prompts_wake, "vm_running", vm_running)

    def use(deliverer: Locking) -> None:
        monkeypatch.setattr(delivery, "deliverer_for", lambda _context: deliverer)
        monkeypatch.setattr(drivers, "deliverer_for", lambda _context: deliverer)

    return use


async def _idle(pool: AsyncConnectionPool[Any], state: str = "idle") -> None:
    async with pool.connection() as conn:
        await session(conn)
        await records.update(conn, MAIN, state=state)


async def _person(pool: AsyncConnectionPool[Any], state: str) -> None:
    """A prompt of a person in the runner's queue: `pending` (waits), or `accepted` (its turn began)."""
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.prompt_delivery (event_id, session_id, task_id, scope_seq, state)"
            " VALUES (%s, %s, %s, 1, %s)",
            (EVENT, MAIN, TASK, state),
        )


def _context() -> Any:
    return SimpleNamespace(log=SimpleNamespace(write=lambda _text: None, flush=lambda: None))


def test_an_idle_session_at_its_turn_end_gets_the_continuation(store_dsn: str, rig: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.DELIVERED
        assert env.prompts == [(MAIN, PROMPT, TEXT)]

    _run(store_dsn, body)


def test_a_suspended_session_is_never_resumed_for_it(store_dsn: str, rig: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        deliverer = Locking(env)
        rig(deliverer)
        await _idle(pool, "suspended")
        assert await delivery.hand(_context(), NOTICE) == delivery.HELD
        assert (env.prompts, deliverer.resumed) == ([], [])

    _run(store_dsn, body)


def test_a_waiting_instruction_of_a_person_is_not_handed_first_and_followed(store_dsn: str, rig: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        deliverer = Locking(env)
        rig(deliverer)
        await _idle(pool)
        await _person(pool, "pending")
        assert await delivery.hand(_context(), NOTICE) == delivery.HELD
        assert (env.prompts, deliverer.advanced) == ([], [])

    _run(store_dsn, body)


@pytest.mark.parametrize("meanwhile", ["accepted", "pending", "wanted", "suspended"])
def test_what_came_while_the_hand_over_waited_for_the_lock_holds_it(store_dsn: str, rig: Any, meanwhile: str) -> None:
    """Between the turn read before the lock and the hand-over under it: a person's prompt accepted (a newer turn), one
    waiting, one waiting for the lock itself, or a suspension - the continuation is held and stored for nobody."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        deliverer = Locking(env)

        async def entered() -> None:
            if meanwhile in ("accepted", "pending"):
                await _person(pool, meanwhile)
            elif meanwhile == "wanted":
                deliverer.wanted[MAIN] = 1
            else:
                async with pool.connection() as conn:
                    await records.update(conn, MAIN, state="suspended")

        deliverer.entered = entered
        rig(deliverer)
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.HELD
        assert (env.prompts, deliverer.resumed, deliverer.advanced) == ([], [], [])
        async with pool.connection() as conn:
            stored = await conn.execute("SELECT count(*) FROM runner.platform_prompt WHERE prompt_id = %s", (PROMPT,))
            assert await stored.fetchone() == (0,)

    _run(store_dsn, body)


def test_a_working_session_holds_it(store_dsn: str, rig: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        rig(Locking(env))
        await _idle(pool, "working")
        assert await delivery.hand(_context(), NOTICE) == delivery.HELD
        assert env.prompts == []

    _run(store_dsn, body)


def test_a_prompt_with_still_gives_way_to_a_waiting_instruction_before_the_lock(store_dsn: str, rig: Any) -> None:
    """`drivers.deliver` with `still`: an instruction of a person that waits is neither handed first nor followed; the
    hand-over ends before it takes the session's lock and asks `still` nothing."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        locked: list[bool] = []
        asked: list[bool] = []

        async def entered() -> None:
            locked.append(True)

        async def still() -> bool:
            asked.append(True)
            return True

        deliverer = Locking(env, entered)
        rig(deliverer)
        await _idle(pool)
        await _person(pool, "pending")
        handed = await drivers.deliver(_context(), MAIN, PROMPT, TEXT, line=LINE, still=still)
        assert (handed, locked, asked, env.prompts, deliverer.advanced) == (False, [], [], [], [])

    _run(store_dsn, body)


@pytest.mark.parametrize("state", [None, "suspended", "resuming", "stopped", "failed"])
def test_running_vm_answers_none_and_never_resumes(store_dsn: str, rig: Any, state: str | None) -> None:
    """`prompts.wake.running_vm`: no VM for a session the runner does not know (None), one that is paused or on its
    way back, and one that ended - and no resume for any of them."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        deliverer = Locking(env)
        rig(deliverer)
        if state is not None:
            await _idle(pool, state)
        assert await prompts_wake.running_vm(deliverer, MAIN) is None
        assert deliverer.resumed == []

    _run(store_dsn, body)


def test_running_vm_of_an_idle_session_is_its_running_vm(store_dsn: str, rig: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        deliverer = Locking(env)
        rig(deliverer)
        await _idle(pool)
        found = await prompts_wake.running_vm(deliverer, MAIN)
        assert (found.id, deliverer.resumed) == ("vm-00000001", [])

    _run(store_dsn, body)


def test_idle_turn_without_a_deliverer_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(delivery, "deliverer_for", lambda _context: None)

    async def body() -> None:
        assert await delivery.idle_turn(_context(), MAIN) is None

    asyncio.run(body())


def test_idle_turn_of_a_session_the_runner_does_not_know_is_none(store_dsn: str, rig: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig(Locking(Env(pool)))
        assert await delivery.idle_turn(_context(), MAIN) is None

    _run(store_dsn, body)


def test_idle_turn_names_the_state_and_the_last_accepted_prompt(store_dsn: str, rig: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig(Locking(Env(pool)))
        await _idle(pool)
        before = await delivery.idle_turn(_context(), MAIN)
        await _person(pool, "accepted")
        after = await delivery.idle_turn(_context(), MAIN)
        assert before is not None
        assert after is not None
        assert (before[0], after[0]) == ("idle", "idle")
        assert before != after

    _run(store_dsn, body)
